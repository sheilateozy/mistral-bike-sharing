"""Forecast accuracy: is Timestral closer than averages?

The forecast metric, on saved Timestral runs and the real hours after them: the
average miss (mean absolute error) of Timestral's 0.50 level at steps 1, 2 and 3, for
the bike count, pick-ups and returns, against averages (`usual_ahead`): the usual
riders of that clock hour and kind of day as of the clock; for the bike count, the
count now plus the running usual change. Both bike counts are clipped to 0..docks;
`bikes_unclipped` shows the miss without the clip. The truth is the real hour as
counted: an hour with fewer than 4 flow marks, an out-of-service mark or a dead station
isn't scored. An hour with 5 or more minutes empty or full is "stuck": its counted
flows are capped, so the accuracy is also given without those hours.

The lead is averages' miss minus Timestral's (above 0: Timestral is closer). Its 95%
range comes from resampling whole Paris days 2,000 times; a day is won when Timestral's
average miss that day is the smaller.

The ranges check a second thing: whether Timestral knows how sure it can be. Each
forecast made 1 hour ahead is kept with its 10%, 50% and 90% ranges and the real number,
so the page can count how often the real number lands inside.
"""

import asyncio
import dataclasses
import datetime
import decimal
import itertools
import json
import pathlib
import statistics
from collections.abc import Collection, Sequence
from typing import Any, Final

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent import tables
from velib.agent.job.choose_stations import riders_turned_away
from velib.agent.job.choose_stations.riders_turned_away import STEPS
from velib.agent.job.gather_facts import history, this_hour
from velib.evals import confidence_range
from velib.evals.riders_saved.replay_riders import HourRiders
from velib.evals.riders_saved.score_days import HELD_OUT, PARIS, SessionFactory, day_hour_ends
from velib.shared.database_tables import StationHour

SERIES: Final = ("bikes", "bikes_unclipped", "pickups", "returns")
# The ends of the 90%, 50% and 10% ranges, from the lowest level to the highest.
RANGE_LEVELS: Final = tuple(
    decimal.Decimal(level) for level in ("0.05", "0.25", "0.45", "0.55", "0.75", "0.95")
)
STUCK_MINUTES: Final = 5
# Clocks made from 06:00 to 19:00 Paris, so every forecast is made inside 06:00 to 20:00.
DAYTIME: Final = range(6, 20)
HOUR: Final = datetime.timedelta(hours=1)


@dataclasses.dataclass(frozen=True)
class Miss:
    """One forecast's absolute miss at one step: Timestral's middle and averages'.

    `paris_hour` is the clock's Paris hour; `stuck` marks a real hour with 5 or more
    minutes empty or full. `real` is the real number and `levels` every level of
    Timestral's forecast of it, not clipped.
    """

    day: datetime.date
    paris_hour: int
    step: int
    series: str
    stuck: bool
    timestral: float
    averages: float
    station_id: int
    clock: datetime.datetime
    real: int
    levels: riders_turned_away.Levels


def ranges(misses: Sequence[Miss]) -> dict[str, list[list[Any]]]:
    """Each series' forecasts made 1 hour ahead, from the lowest middle to the highest.

    One list a forecast, kept short because a live week has thousands: the station, the
    clock it was made at, the real number, then its value at each of `RANGE_LEVELS`.
    """
    found: dict[str, list[list[Any]]] = {}
    for series in ("bikes", "pickups", "returns"):
        ahead = sorted(
            (miss for miss in misses if miss.series == series and miss.step == 1),
            key=lambda miss: (miss.levels[riders_turned_away.MIDDLE], miss.station_id, miss.clock),
        )
        found[series] = [
            [
                miss.station_id,
                miss.clock.isoformat(),
                miss.real,
                *(round(miss.levels[level], 6) for level in RANGE_LEVELS),
            ]
            for miss in ahead
        ]
    return found


def _fit(row: StationHour | None) -> bool:
    """Whether a real hour's flows can be scored: seen, all 4 flow marks, in service.

    A dead station's hour never gets here: `station_cases` skips it first.
    """
    return (
        row is not None
        and row.flow_marks == history.FLOW_MARKS_IN_AN_HOUR
        and not row.marks_out_of_service
    )


def station_cases(
    clock: datetime.datetime,
    now: StationHour,
    forecast: riders_turned_away.Forecast,
    usual: Sequence[HourRiders] | None,
    real: Sequence[StationHour | None],
) -> list[Miss]:
    """Every miss of one station's forecast made at `clock`.

    `now` is the hour ending at the clock (its `docks` are free docks), `usual` the
    usual riders of the 3 hours ahead (None: no averages forecast, so no miss), and
    `real` the 3 real hours after the clock. A real hour with no count reading, a dead
    station or flows that can't be trusted gives no miss.
    """
    if now.bikes is None or now.docks is None:  # no reading at the clock: nothing to score
        return []
    docks = now.bikes + now.docks
    day, paris_hour = clock.astimezone(PARIS).date(), clock.astimezone(PARIS).hour
    clip = lambda value: min(max(value, 0.0), float(docks))
    misses: list[Miss] = []
    averages_count = float(now.bikes)
    for step, row in enumerate(real, start=1):
        levels = forecast.bikes[step - 1]
        if usual is not None:
            averages_count += usual[step - 1].returns - usual[step - 1].pickups
        if row is None or row.is_dead or row.bikes is None:
            continue
        if usual is None or not _fit(row) or row.pickups is None or row.returns is None:
            continue  # no averages forecast, or flows that can't be trusted (the None checks narrow types)
        stuck = max(row.readings_empty, row.readings_full) >= STUCK_MINUTES
        middle = levels[riders_turned_away.MIDDLE]
        pairs = {
            "bikes": (clip(middle), clip(averages_count), row.bikes, levels),
            "bikes_unclipped": (middle, averages_count, row.bikes, levels),
            "pickups": (
                forecast.pickups[step - 1][riders_turned_away.MIDDLE],
                usual[step - 1].pickups,
                row.pickups,
                forecast.pickups[step - 1],
            ),
            "returns": (
                forecast.returns[step - 1][riders_turned_away.MIDDLE],
                usual[step - 1].returns,
                row.returns,
                forecast.returns[step - 1],
            ),
        }
        misses += [
            Miss(
                day,
                paris_hour,
                step,
                series,
                stuck,
                abs(timestral - truth),
                abs(averages - truth),
                now.station_id,
                clock,
                truth,
                every_level,
            )
            for series, (timestral, averages, truth, every_level) in pairs.items()
        ]
    return misses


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
            span = confidence_range.resampled_range(by_day, _lead)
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


async def usual_ahead(
    session: sqlalchemy.ext.asyncio.AsyncSession, stations: Sequence[int], clock: datetime.datetime
) -> dict[int, list[HourRiders] | None]:
    """Each station's usual riders of the 3 hours after `clock`, as of `clock`.

    The hours match by Paris clock hour and kind of day. A station is None if any of
    the 3 hours lacks its usual pick-ups or returns: then it has no averages forecast.
    """
    seen = await history.usual_hours(session, stations, clock)
    ends = [clock + step * HOUR for step in range(1, STEPS + 1)]
    calendar = await history.calendar_hours(session, ends)
    found: dict[int, list[HourRiders] | None] = {}
    for station in stations:
        hours = []
        for end in ends:
            day = calendar.get(end)
            usual = seen.get((station, day.paris_hour, day.working_day)) if day else None
            if usual is None or usual.pickups is None or usual.returns is None:
                break
            hours.append(HourRiders(usual.pickups, usual.returns))
        found[station] = hours if len(hours) == STEPS else None
    return found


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
    async with session_factory() as session:
        clocks, misses = await _misses(
            session, day_clocks(first_day, last_day), stations, live_only=False
        )
    # Resampling every share 2,000 times is CPU work, and writing is file I/O: off the loop.
    return await asyncio.to_thread(_summarise, first_day, last_day, clocks, misses, out_dir)


def day_clocks(first_day: datetime.date, last_day: datetime.date) -> list[datetime.datetime]:
    """Every clock of the Paris days whose 3 hours end by the last day's end.

    Refuses the held-out week, and a first day after the last.
    """
    if first_day > last_day:
        raise ValueError(f"the first day {first_day} comes after the last {last_day}")
    if last_day >= HELD_OUT[0]:
        raise ValueError(f"{first_day} to {last_day}: days from {HELD_OUT[0]} on are held out")
    days = [first_day + datetime.timedelta(days=n) for n in range((last_day - first_day).days + 1)]
    end = day_hour_ends(last_day)[-1]
    return [
        clock
        for clock in (hour_end - HOUR for day in days for hour_end in day_hour_ends(day))
        if clock + STEPS * HOUR <= end
    ]


@dataclasses.dataclass(frozen=True)
class Accuracies:
    """The accuracy over every clock asked for, and over each Paris day with a forecast scored.

    Each is `accuracy`'s tables with the forecasts' `ranges`, as JSON reads them.
    """

    whole: dict[str, Any]
    days: dict[datetime.date, dict[str, Any]]


async def live_accuracy(
    session_factory: SessionFactory,
    stations: Sequence[int],
    *,
    days: Collection[datetime.date],
    built: datetime.datetime,
) -> Accuracies | None:
    """The accuracy of the forecasts made live on the Paris `days`, as JSON reads it.

    Every clock of those days with a live Timestral run whose 3 hours are built by
    `built`; a run made for a replay is never counted. All clocks, stuck hours kept.
    None when no clock had a run.
    """
    async with session_factory() as session:
        made = await session.scalars(
            sqlalchemy.select(tables.ForecastRun.as_of)
            .where(
                tables.ForecastRun.run_kind == tables.RunKind.LIVE,
                tables.ForecastRun.source == tables.Source.TIMESTRAL,
                tables.ForecastRun.status == tables.ForecastRunStatus.OK,
                tables.ForecastRun.as_of <= built - STEPS * HOUR,
            )
            .distinct()
            .order_by(tables.ForecastRun.as_of)
        )
        clocks = [clock for clock in made if clock.astimezone(PARIS).date() in days]
    return await accuracy_at(session_factory, clocks, stations, live_only=True)


async def accuracy_at(
    session_factory: SessionFactory,
    clocks: Sequence[datetime.datetime],
    stations: Sequence[int],
    *,
    live_only: bool,
) -> Accuracies | None:
    """The accuracy of the saved Timestral runs made at `clocks`, as JSON reads it.

    All clocks, stuck hours kept. `live_only` reads live runs alone; otherwise a live
    run at a clock is preferred, then the newest replay run, as the agent's views do.
    None when no clock had a run. Every forecast is read and scored once, then split by day.
    """
    async with session_factory() as session:
        scored, misses = await _misses(session, clocks, stations, live_only=live_only)
    # Resampling every share 2,000 times is CPU work: off the loop.
    return await asyncio.to_thread(_accuracies, misses) if scored else None


def _accuracies(misses: Sequence[Miss]) -> Accuracies:
    """`misses` together, then each Paris day's alone."""

    def tables_of(some: Sequence[Miss]) -> dict[str, Any]:
        return json.loads(json.dumps(accuracy(some))) | {"ranges": ranges(some)}

    days = sorted({miss.day for miss in misses})
    return Accuracies(
        tables_of(misses), {day: tables_of([m for m in misses if m.day == day]) for day in days}
    )


async def _misses(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    clocks: Sequence[datetime.datetime],
    stations: Sequence[int],
    *,
    live_only: bool,
) -> tuple[int, list[Miss]]:
    """Every miss of the saved Timestral runs made at `clocks`; and how many clocks had a run."""
    misses: list[Miss] = []
    scored = 0
    for clock in clocks:
        run = await this_hour.forecast_run(session, clock, live_only=live_only)
        if run is None:
            continue
        scored += 1
        levels = await this_hour.forecast_levels(session, run.forecast_run_id, stations)
        misses += await misses_at(session, clock, stations, levels)
    return scored, misses


async def misses_at(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    clock: datetime.datetime,
    stations: Sequence[int],
    levels: this_hour.RunLevels,
) -> list[Miss]:
    """Every miss of the forecast `levels` made at `clock`, against the 3 real hours after it."""
    misses: list[Miss] = []
    ends = [clock + step * HOUR for step in range(STEPS + 1)]
    hours = await history.real_hours(session, stations, ends)
    usual = await usual_ahead(session, stations, clock)
    for station_id in stations:
        now = hours.get((station_id, clock))
        forecast = this_hour.station_now(station_id, now, levels).forecast
        if now is None or now.bikes is None or now.docks is None or forecast is None:
            continue
        misses += station_cases(
            clock, now, forecast, usual.get(station_id),
            [hours.get((station_id, moment)) for moment in ends[1:]],
        )  # fmt: skip
    return misses


def _summarise(
    first_day: datetime.date,
    last_day: datetime.date,
    clocks: int,
    misses: Sequence[Miss],
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """The accuracy in every cut, written to `out_dir`/summary.json and returned as JSON reads them."""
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
    }
    summary = json.loads(json.dumps(summary))  # keys as JSON writes them (steps become "1")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary
