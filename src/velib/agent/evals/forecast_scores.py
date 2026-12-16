"""Forecast scores: is Timestral closer than averages, and are its stated chances honest?

The spec's two forecast metrics, on saved Timestral runs and the real hours after them:

- Accuracy: the average miss (mean absolute error) of Timestral's 0.50 level at steps
  1, 2 and 3, for the bike count, pick-ups and returns, against averages: the usual
  riders of that clock hour and kind of day as of the clock, as the need list's
  averages rung reads them; for the bike count, the count now plus the running usual
  change. Both bike counts are clipped to 0..docks; `bikes_unclipped` shows the miss
  without the clip. The truth is the real hour as counted: an hour with fewer than 4
  flow marks, an out-of-service mark or a dead station isn't scored. An hour with 5
  or more minutes empty or full is "stuck": its counted flows are capped, so the
  accuracy is also given without those hours.
- Honest chances, step by step: the chance of full (and of empty) at each step as the
  need list builds it (`needs.step_chance`), against whether the real count was full
  (or empty) at that step's end by the same test. A second table, a lower bound: the
  need list's own chance (the largest step) against real trouble within 3 hours (the
  real count at full, or at 0, at the end of step 1, 2 or 3), leaving out station-hours
  already full (or empty) at the clock.

The lead is averages' miss minus Timestral's (above 0: Timestral is closer). Its 95%
range comes from resampling whole Paris days 2,000 times; a day is won when Timestral's
average miss that day is the smaller.
"""

import asyncio
import dataclasses
import datetime
import itertools
import json
import pathlib
import statistics
from collections.abc import Callable, Sequence
from typing import Any, Final, Literal

from velib.agent import readers
from velib.agent.evals import stats
from velib.agent.evals.replay import HourRiders
from velib.agent.evals.score import HELD_OUT, PARIS, SessionFactory, day_hour_ends, usual_ahead
from velib.agent.job import inputs, needs
from velib.agent.job.needs import STEPS
from velib.models import StationHour

SERIES: Final = ("bikes", "bikes_unclipped", "pickups", "returns")
STUCK_MINUTES: Final = 5
# Clocks made from 06:00 to 19:00 Paris, so every forecast is made inside 06:00 to 20:00.
DAYTIME: Final = range(6, 20)
HOUR: Final = datetime.timedelta(hours=1)
type Side = Literal["full", "empty"]


@dataclasses.dataclass(frozen=True)
class Miss:
    """One forecast's absolute miss at one step: Timestral's middle and averages'.

    `paris_hour` is the clock's Paris hour; `stuck` marks a real hour with 5 or more
    minutes empty or full.
    """

    day: datetime.date
    paris_hour: int
    step: int
    series: str
    stuck: bool
    timestral: float
    averages: float


@dataclasses.dataclass(frozen=True)
class Chance:
    """One stated chance and whether it happened.

    `step` is 1 to 3 for a step's own chance, None for the need list's own chance
    (the largest step) against trouble within 3 hours; `already` marks a station
    already on that side at the clock (used by the lower bound only).
    """

    day: datetime.date
    step: int | None
    side: Side
    stated: float
    happened: bool
    already: bool = False


def _fit(row: StationHour | None) -> bool:
    """Whether a real hour's flows can be scored: seen, all 4 flow marks, in service.

    A dead station's hour never gets here: `station_cases` skips it first.
    """
    return (
        row is not None
        and row.flow_marks == readers.FLOW_MARKS_IN_AN_HOUR
        and not row.marks_out_of_service
    )


def station_cases(
    clock: datetime.datetime,
    now: StationHour,
    forecast: needs.Forecast,
    usual: Sequence[HourRiders] | None,
    real: Sequence[StationHour | None],
) -> tuple[list[Miss], list[Chance]]:
    """Every miss and stated chance of one station's forecast made at `clock`.

    `now` is the hour ending at the clock (its `docks` are free docks), `usual` the
    usual riders of the 3 hours ahead (None: no averages forecast, so no miss), and
    `real` the 3 real hours after the clock. A real hour with no count reading (or a
    dead station) gives no chance, and no miss either.
    """
    if now.bikes is None or now.docks is None:  # no reading at the clock: nothing to score
        return [], []
    docks = now.bikes + now.docks
    day, paris_hour = clock.astimezone(PARIS).date(), clock.astimezone(PARIS).hour
    clip = lambda value: min(max(value, 0.0), float(docks))
    misses: list[Miss] = []
    chances: list[Chance] = []
    averages_count = float(now.bikes)
    for step, row in enumerate(real, start=1):
        levels = forecast.bikes[step - 1]
        if usual is not None:
            averages_count += usual[step - 1].returns - usual[step - 1].pickups
        if row is None or row.is_dead or row.bikes is None:
            continue
        chance = needs.step_chance(levels, docks)
        chances += [
            Chance(day, step, "full", chance.chance_full, row.bikes >= docks),
            Chance(day, step, "empty", chance.chance_empty, row.bikes <= 0),
        ]
        if usual is None or not _fit(row) or row.pickups is None or row.returns is None:
            continue  # no averages forecast, or flows that can't be trusted (the None checks narrow types)
        stuck = max(row.readings_empty, row.readings_full) >= STUCK_MINUTES
        middle = levels[needs.MIDDLE]
        pairs = {
            "bikes": (clip(middle), clip(averages_count), row.bikes),
            "bikes_unclipped": (middle, averages_count, row.bikes),
            "pickups": (
                forecast.pickups[step - 1][needs.MIDDLE],
                usual[step - 1].pickups,
                row.pickups,
            ),
            "returns": (
                forecast.returns[step - 1][needs.MIDDLE],
                usual[step - 1].returns,
                row.returns,
            ),
        }
        misses += [
            Miss(
                day, paris_hour, step, series, stuck, abs(timestral - truth), abs(averages - truth)
            )
            for series, (timestral, averages, truth) in pairs.items()
        ]
    seen = [row for row in real if row is not None and not row.is_dead and row.bikes is not None]
    if len(seen) == len(real):
        steps = [needs.step_chance(levels, docks) for levels in forecast.bikes]
        chances += [
            Chance(day, None, "full", max(one.chance_full for one in steps),
                   any(row.docks == 0 for row in seen), already=now.docks == 0),
            Chance(day, None, "empty", max(one.chance_empty for one in steps),
                   any(row.bikes == 0 for row in seen), already=now.bikes == 0),
        ]  # fmt: skip
    return misses, chances


def accuracy(
    misses: Sequence[Miss], *, paris_hours: range | None = None, with_stuck: bool = True
) -> dict[str, dict[int, dict[str, Any]]]:
    """Each series' and step's average miss for both forecasts, the lead with its range, and days won."""
    kept = [
        miss
        for miss in misses
        if (paris_hours is None or miss.paris_hour in paris_hours)
        and (with_stuck or not miss.stuck)
    ]
    found: dict[str, dict[int, dict[str, Any]]] = {}
    for series in SERIES:
        found[series] = {}
        for step in range(1, STEPS + 1):
            cases = [miss for miss in kept if miss.series == series and miss.step == step]
            by_day = [list(group) for _, group in itertools.groupby(
                sorted(cases, key=lambda miss: miss.day), key=lambda miss: miss.day)]  # fmt: skip
            span = stats.resampled_range(by_day, _lead)
            found[series][step] = {
                "cases": len(cases),
                "days": len(by_day),
                "timestral": statistics.fmean(miss.timestral for miss in cases) if cases else None,
                "averages": statistics.fmean(miss.averages for miss in cases) if cases else None,
                "lead": _lead(by_day),
                "low": span[0] if span else None,
                "high": span[1] if span else None,
                "days_won": sum((_lead([day]) or 0) > 0 for day in by_day),
            }
    return found


def _lead(days: Sequence[Sequence[Miss]]) -> float | None:
    """Averages' average miss minus Timestral's over the days pooled, or None with no case."""
    cases = [miss for day in days for miss in day]
    if not cases:
        return None
    return statistics.fmean(miss.averages - miss.timestral for miss in cases)


def honesty(chances: Sequence[Chance], *, lower_bound: bool = False) -> dict[str, Any]:
    """Bands of 10 points with how often each really happened, and a Brier score per side.

    By default the step-by-step chances, per step and pooled. With `lower_bound`, the
    need list's own chances, without and with the station-hours already stuck.
    """
    found: dict[str, Any] = {}
    for side in ("full", "empty"):
        if lower_bound:
            own = [one for one in chances if one.step is None and one.side == side]
            found[side] = _bands([one for one in own if not one.already])
            found[f"{side}_with_already_stuck"] = _bands(own)
            continue
        stepped = [one for one in chances if one.step is not None and one.side == side]
        found[side] = {
            "steps": {
                step: _bands([one for one in stepped if one.step == step])
                for step in range(1, STEPS + 1)
            },
            "pooled": _bands(stepped),
        }
    return found


def _bands(chances: Sequence[Chance]) -> dict[str, Any]:
    """The bands that hold a case (0-10% up to 90-100%, 100% in the top one), and the Brier score."""
    band: Callable[[Chance], int] = lambda one: min(int(one.stated * 10), 9)
    bands = []
    for number, group in itertools.groupby(sorted(chances, key=band), key=band):
        held = list(group)
        bands.append({
            "band": f"{number * 10}-{number * 10 + 10}%",
            "cases": len(held),
            "stated": statistics.fmean(one.stated for one in held),
            "happened": sum(one.happened for one in held),
            "share": sum(one.happened for one in held) / len(held),
        })  # fmt: skip
    return {
        "cases": len(chances),
        "stated": statistics.fmean(one.stated for one in chances) if chances else None,
        "happened": sum(one.happened for one in chances),
        "brier": statistics.fmean((one.stated - one.happened) ** 2 for one in chances)
        if chances
        else None,
        "bands": bands,
    }


async def score_forecast_days(
    session_factory: SessionFactory,
    *,
    first_day: datetime.date,
    last_day: datetime.date,
    stations: Sequence[int],
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """Score every saved Timestral run made on the Paris days; write summary.json; return it.

    A clock whose 3 hours run past the last day is skipped. Refuses the held-out week.
    """
    if first_day > last_day:
        raise ValueError(f"the first day {first_day} comes after the last {last_day}")
    if last_day >= HELD_OUT[0]:
        raise ValueError(f"{first_day} to {last_day}: days from {HELD_OUT[0]} on are held out")
    days = [first_day + datetime.timedelta(days=n) for n in range((last_day - first_day).days + 1)]
    end = day_hour_ends(last_day)[-1]
    misses: list[Miss] = []
    chances: list[Chance] = []
    clocks = 0
    async with session_factory() as session:
        for clock in (hour_end - HOUR for day in days for hour_end in day_hour_ends(day)):
            if clock + STEPS * HOUR > end:
                continue
            run = await inputs.forecast_run(session, clock, live_only=False)
            if run is None:
                continue
            clocks += 1
            levels = await inputs.forecast_levels(session, run.forecast_run_id, stations)
            ends = [clock + step * HOUR for step in range(STEPS + 1)]
            hours = await readers.real_hours(session, stations, ends)
            usual = await usual_ahead(session, stations, clock)
            for station_id in stations:
                now = hours.get((station_id, clock))
                forecast = inputs.station_now(station_id, now, levels).forecast
                if now is None or now.bikes is None or now.docks is None or forecast is None:
                    continue
                found = station_cases(
                    clock, now, forecast, usual.get(station_id),
                    [hours.get((station_id, moment)) for moment in ends[1:]],
                )  # fmt: skip
                misses += found[0]
                chances += found[1]
    # Resampling every share 2,000 times is CPU work, and writing is file I/O: off the loop.
    return await asyncio.to_thread(
        _summarise, first_day, last_day, clocks, misses, chances, out_dir
    )


def _summarise(
    first_day: datetime.date,
    last_day: datetime.date,
    clocks: int,
    misses: Sequence[Miss],
    chances: Sequence[Chance],
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """Both metrics in every cut, written to `out_dir`/summary.json and returned as JSON reads them."""
    summary = {
        "first_day": first_day.isoformat(),
        "last_day": last_day.isoformat(),
        "clocks": clocks,
        "accuracy": {
            window: {
                name: accuracy(misses, paris_hours=hours, with_stuck=with_stuck)
                for name, with_stuck in (("with_stuck", True), ("without_stuck", False))
            }
            for window, hours in (("all_clocks", None), ("daytime", DAYTIME))
        },
        "honest_chances": honesty(chances),
        "lower_bound": honesty(chances, lower_bound=True),
    }
    summary = json.loads(json.dumps(summary))  # keys as JSON writes them (steps become "1")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary
