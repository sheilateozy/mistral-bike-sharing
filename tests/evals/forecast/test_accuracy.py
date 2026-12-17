"""Forecast accuracy: Timestral's middle against averages.

One station of 10 docks holds 3 bikes at the clock (8:00 UTC on 2 Dec, Paris 09:00).
"""

import asyncio
import datetime
import json
import pathlib
import uuid

import pytest
import sqlalchemy

from tests.evals.riders_saved.test_score_days import _save_hours
from tests.support.agent_rows import (
    HOUR,
    SessionFactory,
    forecast_run,
    save,
    save_calendar,
    station_hour,
    utc,
)
from velib.agent import tables
from velib.agent.job.choose_stations import riders_turned_away
from velib.evals import __main__ as evals_command
from velib.evals.forecast import accuracy as forecast_scores
from velib.evals.forecast.accuracy import Miss
from velib.evals.riders_saved.replay_riders import HourRiders
from velib.shared.database_tables import StationHour

T = utc(12, 2, 8)
DAY = datetime.date(2026, 12, 2)
STATION = 71
OTHER = 72
SKEW = 53


def _levels(low: float, high: float, cut: float) -> dict:
    """Every level below `cut` holds `low`, the rest `high`."""
    return {level: (low if level < cut else high) for level in tables.KNOTS}


def _forecast() -> riders_turned_away.Forecast:
    """Bike count: step 1 is 5 below the 0.30 level, 12 from it to the middle and 14 above
    (middle 12, chance of full 0.70); step 2 is 2 everywhere; step 3 is 0 everywhere
    (chance of empty 0.99). Middle pick-ups 1, 2, 3 and returns 4, 0, 1, below the
    middle 0 and above it 9."""
    return riders_turned_away.Forecast(
        bikes=[
            _levels(5, 12, 0.30) | {level: 14 for level in tables.KNOTS if level >= 0.55},
            _levels(2, 2, 0),
            _levels(0, 0, 0),
        ],
        pickups=[_levels(0, 9, 0.5) | {riders_turned_away.MIDDLE: value} for value in (1, 2, 3)],
        returns=[_levels(0, 9, 0.5) | {riders_turned_away.MIDDLE: value} for value in (4, 0, 1)],
    )


def _row(ts: datetime.datetime, **changed: object) -> StationHour:
    return StationHour(**station_hour(STATION, ts, **changed))


def test_one_station_hour_gives_each_series_miss() -> None:
    now = _row(T, bikes=3, docks=7)  # docks here are free docks: 10 in all
    usual = [HourRiders(2, 1), HourRiders(0, 5), HourRiders(1, 1)]  # averages: 2, 7, 7 bikes
    real = [
        _row(T + HOUR, bikes=10, docks=0, pickups=1, returns=5, readings_full=6),
        _row(T + 2 * HOUR, bikes=2, docks=8, pickups=3, returns=0, readings_empty=4),
        _row(T + 3 * HOUR, bikes=0, docks=10, flow_marks=3),  # its flows can't be trusted
    ]
    misses = forecast_scores.station_cases(T, now, _forecast(), usual, real)
    found = {
        (miss.step, miss.series): (miss.timestral, miss.averages, miss.stuck) for miss in misses
    }
    assert found == {
        (1, "bikes"): (0, 8, True),  # Timestral's 12 is clipped to the 10 docks
        (1, "bikes_unclipped"): (2, 8, True),
        (1, "pickups"): (0, 1, True),
        (1, "returns"): (1, 4, True),
        (2, "bikes"): (0, 5, False),
        (2, "bikes_unclipped"): (0, 5, False),
        (2, "pickups"): (1, 3, False),
        (2, "returns"): (0, 5, False),
    }
    assert {miss.paris_hour for miss in misses} == {9}
    assert {miss.day for miss in misses} == {DAY}


def test_no_usual_value_means_no_miss() -> None:
    now = _row(T, bikes=0, docks=10)
    real = [_row(T + step * HOUR, bikes=0, docks=10) for step in (1, 2, 3)]
    assert forecast_scores.station_cases(T, now, _forecast(), None, real) == []


def _miss(day: int, step: int, timestral: float, averages: float, **changed: object) -> Miss:
    """A pick-ups miss of a 09:00 clock on a calm hour, `day` of November, with fields changed."""
    shape = {"day": datetime.date(2026, 11, day), "paris_hour": 9, "step": step,
             "series": "pickups", "stuck": False, "timestral": timestral, "averages": averages,
             "station_id": STATION, "clock": T, "real": 1, "levels": _levels(0, 2, 0.5)}  # fmt: skip
    return Miss(**(shape | changed))  # ty: ignore[invalid-argument-type] # the shape's types are Miss's


def test_accuracy_gives_each_miss_the_lead_its_range_and_the_days_won() -> None:
    misses = [
        *(_miss(20 + n, 1, 1.0, 2.0 + n % 2) for n in range(6)),  # Timestral wins every day
        _miss(20, 1, 9.0, 0.0, paris_hour=3),  # outside 06:00 to 20:00
        _miss(21, 1, 9.0, 0.0, stuck=True),
    ]
    every = forecast_scores.accuracy(misses)["pickups"][1]
    assert (every["cases"], every["days"]) == (8, 6)
    assert every["timestral"] == pytest.approx(24 / 8)
    assert every["averages"] == pytest.approx(15 / 8)
    assert every["lead"] == pytest.approx(15 / 8 - 24 / 8)
    calm = forecast_scores.accuracy(misses, paris_hours=range(6, 20), with_stuck=False)
    calm_step = calm["pickups"][1]
    assert (calm_step["cases"], calm_step["days_won"]) == (6, 6)
    assert calm_step["lead"] == pytest.approx(15 / 6 - 1)
    assert calm_step["low"] <= calm_step["lead"] <= calm_step["high"]
    assert calm_step["low"] > 0


def test_the_ranges_are_the_forecasts_1_hour_ahead_from_the_lowest_middle_to_the_highest() -> None:
    """Six levels, outermost first on each side; a forecast 2 hours ahead is left out."""
    rising = {level: float(level) for level in tables.KNOTS}
    misses = [
        _miss(20, 1, 0, 0, real=7, levels={level: 10 + value for level, value in rising.items()}),
        _miss(20, 1, 0, 0, real=0, levels=rising, station_id=OTHER),
        _miss(20, 2, 0, 0, real=3, levels=rising),
    ]
    assert forecast_scores.ranges(misses) == {
        "bikes": [],
        "pickups": [
            [OTHER, T.isoformat(), 0, 0.05, 0.25, 0.45, 0.55, 0.75, 0.95],
            [STATION, T.isoformat(), 7, 10.05, 10.25, 10.45, 10.55, 10.75, 10.95],
        ],
        "returns": [],
    }


def test_the_ranges_are_in_order_of_the_middle_not_the_low_end_or_the_real_number() -> None:
    def levels(low: float, middle: float) -> dict:
        return _levels(low, 9, 0.5) | {riders_turned_away.MIDDLE: middle}

    misses = [
        _miss(20, 1, 0, 0, real=0, levels=levels(1, 6)),
        _miss(20, 1, 0, 0, real=8, levels=levels(3, 4), station_id=OTHER),
    ]
    found = forecast_scores.ranges(misses)["pickups"]
    assert [station for station, *_ in found] == [OTHER, STATION]


def test_the_ranges_hold_the_same_forecasts_the_accuracy_scores_1_hour_ahead() -> None:
    misses = [
        _miss(20, 1, 1, 2),
        _miss(20, 1, 1, 2, stuck=True, station_id=OTHER),
        _miss(21, 1, 1, 2, paris_hour=3, station_id=SKEW),
        _miss(21, 2, 1, 2),
    ]
    found = forecast_scores.ranges(misses)["pickups"]
    assert {station for station, *_ in found} == {STATION, OTHER, SKEW}
    assert len(found) == forecast_scores.accuracy(misses)["pickups"][1]["cases"]


def test_each_series_keeps_its_own_range_and_real_number() -> None:
    """Every series and step has levels and a real number no other has."""
    now = _row(T, bikes=3, docks=17)
    rising = lambda start: {level: start + float(level) for level in tables.KNOTS}
    forecast = riders_turned_away.Forecast(
        bikes=[rising(step) for step in (10, 11, 12)],
        pickups=[rising(step) for step in (20, 21, 22)],
        returns=[rising(step) for step in (30, 31, 32)],
    )
    real = [
        _row(T + step * HOUR, bikes=step, docks=20 - step, pickups=3 + step, returns=6 + step)
        for step in (1, 2, 3)
    ]
    misses = forecast_scores.station_cases(T, now, forecast, [HourRiders(1, 1)] * 3, real)
    at = T.isoformat()
    assert forecast_scores.ranges(misses) == {
        "bikes": [[STATION, at, 1, 10.05, 10.25, 10.45, 10.55, 10.75, 10.95]],
        "pickups": [[STATION, at, 4, 20.05, 20.25, 20.45, 20.55, 20.75, 20.95]],
        "returns": [[STATION, at, 7, 30.05, 30.25, 30.45, 30.55, 30.75, 30.95]],
    }


def test_a_bike_range_past_the_docks_is_kept_as_forecast() -> None:
    now = _row(T, bikes=3, docks=7)  # 10 docks in all
    levels = _levels(-1, 12, 0.5)
    forecast = riders_turned_away.Forecast(
        bikes=[levels] * 3, pickups=[_levels(0, 0, 0)] * 3, returns=[_levels(0, 0, 0)] * 3
    )
    real = [_row(T + step * HOUR, bikes=10, docks=0) for step in (1, 2, 3)]
    misses = forecast_scores.station_cases(T, now, forecast, [HourRiders(1, 1)] * 3, real)
    assert forecast_scores.ranges(misses)["bikes"] == [
        [STATION, T.isoformat(), 10, -1, -1, -1, 12, 12, 12]
    ]


async def _build(
    session_factory: SessionFactory,
    clocks: list[datetime.datetime] | None = None,
    station_id: int = STATION,
    run_kind: str = tables.RunKind.REPLAY,
) -> None:
    """The station above at each clock (default T), with a usual history (the day before,
    same hours) of 2 pick-ups an hour and 1 return, and a Timestral run per clock whose
    middle says 4 bikes at every step."""
    if station_id == STATION:
        await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    for clock in clocks or [T]:
        await _build_clock(session_factory, clock, station_id, run_kind)


async def _build_clock(
    session_factory: SessionFactory,
    clock: datetime.datetime,
    station_id: int,
    run_kind: str = tables.RunKind.REPLAY,
) -> None:
    """One clock's hours, usual history and saved Timestral run."""
    day_before = datetime.timedelta(days=1)
    await _save_hours(
        session_factory,
        [
            station_hour(station_id, clock, bikes=3, docks=7),
            *(
                station_hour(station_id, clock - day_before + step * HOUR, pickups=2, returns=1)
                for step in (1, 2, 3)
            ),
            *(
                station_hour(station_id, clock + step * HOUR, bikes=2, docks=8)
                for step in (1, 2, 3)
            ),
        ],
    )
    run = forecast_run(uuid.uuid4(), clock, source=tables.Source.TIMESTRAL, run_kind=run_kind)
    await save(session_factory, tables.ForecastRun, [run])
    rows = [
        {
            "forecast_run_id": run["forecast_run_id"], "source": run["source"], "as_of": clock,
            "run_kind": run["run_kind"], "station_id": station_id, "target": target,
            "target_ts": clock + step * HOUR, "hours_ahead": step, "level": level, "value": value,
        }
        for target, value in ((tables.Target.BIKES_AVAILABLE, 4.0), (tables.Target.PICKUPS, 0.0),
                              (tables.Target.RETURNS, 0.0))
        for step in (1, 2, 3)
        for level in tables.KNOTS
    ]  # fmt: skip
    await save(session_factory, tables.Forecast, rows)


async def test_the_forecast_days_are_scored_from_the_saved_runs_and_written(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Real count 2 at every step: Timestral's 4 misses by 2. Averages: 3 + 1 - 2 = 2, 1,
    0, so it misses by 0, 1 and 2 bikes."""
    await _build(session_factory)
    summary = await forecast_scores.score_forecast_days(
        session_factory, first_day=DAY, last_day=DAY, stations=[STATION], out_dir=tmp_path
    )
    bikes = summary["accuracy"]["all_clocks"]["with_stuck"]["bikes"]
    assert [bikes[str(step)]["timestral"] for step in (1, 2, 3)] == [2, 2, 2]
    assert [bikes[str(step)]["averages"] for step in (1, 2, 3)] == [0, 1, 2]
    assert json.loads((tmp_path / "summary.json").read_text()) == summary
    assert summary.keys() == {"first_day", "last_day", "clocks", "accuracy"}
    with pytest.raises(ValueError, match="held out"):
        await forecast_scores.score_forecast_days(
            session_factory,
            first_day=DAY,
            last_day=datetime.date(2026, 12, 12),
            stations=[STATION],
            out_dir=tmp_path,
        )


async def test_the_command_scores_the_forecast_days(
    session_factory: SessionFactory,
    database_url: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _build(session_factory)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [STATION])
    day = DAY.isoformat()
    await asyncio.to_thread(
        evals_command.main, ["--forecast-days", day, day, "--out", str(tmp_path)]
    )
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["clocks"] == 1
    assert summary["accuracy"]["all_clocks"]["with_stuck"]["bikes"]["1"]["timestral"] == 2
    with pytest.raises(SystemExit):
        evals_command.main(["--forecast-days", day, day, "--drop-zero", "--out", str(tmp_path)])


def test_the_forecast_days_have_no_database_write() -> None:
    """The accuracy row comes from each run set's own write; the days go to a file only."""
    with pytest.raises(SystemExit):
        evals_command.main(["--forecast-days", "2026-12-02", "2026-12-02", "--write"])


def test_hours_out_of_service_or_dead_give_no_miss_and_5_minutes_is_stuck() -> None:
    now = _row(T, bikes=3, docks=7)
    usual = [HourRiders(2, 1), HourRiders(0, 5), HourRiders(1, 1)]
    real = [
        _row(T + HOUR, bikes=10, docks=0, marks_out_of_service=1),
        _row(T + 2 * HOUR, bikes=2, docks=8, is_dead=True),
        _row(T + 3 * HOUR, bikes=1, docks=9, readings_empty=5),
    ]
    misses = forecast_scores.station_cases(T, now, _forecast(), usual, real)
    assert {(miss.step, miss.stuck) for miss in misses} == {(3, True)}


def test_averages_bike_count_is_clipped_to_the_docks() -> None:
    now = _row(T, bikes=3, docks=7)
    usual = [HourRiders(5, 0), HourRiders(0, 0), HourRiders(0, 0)]  # averages: 3 - 5 = -2
    real = [_row(T + step * HOUR, bikes=1, docks=9) for step in (1, 2, 3)]
    misses = forecast_scores.station_cases(T, now, _forecast(), usual, real)
    averages = {miss.series: miss.averages for miss in misses if miss.step == 1}
    assert (averages["bikes"], averages["bikes_unclipped"]) == (1, 3)  # 0 against -2


def test_a_tied_or_lost_day_is_not_won() -> None:
    misses = [_miss(20, 1, 1.0, 2.0), _miss(21, 1, 1.0, 1.0), _miss(22, 1, 3.0, 1.0)]
    assert forecast_scores.accuracy(misses)["pickups"][1]["days_won"] == 1


async def test_daytime_keeps_clocks_06_to_19_paris_and_a_clock_past_the_last_day_is_skipped(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Runs at 05:00, 09:00, 19:00 and 20:00 Paris (and 06:00 at a second station, so the
    hours don't overlap) are scored; daytime keeps 06:00, 09:00 and 19:00. A run at 22:00
    Paris needs hours past midnight, past the last day: skipped."""
    late = utc(12, 2, 21)
    await _build(session_factory, clocks=[utc(12, 2, hour) for hour in (4, 8, 18, 19)] + [late])
    await _build(session_factory, clocks=[utc(12, 2, 5)], station_id=OTHER)
    summary = await forecast_scores.score_forecast_days(
        session_factory, first_day=DAY, last_day=DAY, stations=[STATION, OTHER], out_dir=tmp_path
    )
    assert summary["clocks"] == 5
    accuracy = summary["accuracy"]
    assert accuracy["all_clocks"]["with_stuck"]["bikes"]["1"]["cases"] == 5
    assert accuracy["daytime"]["with_stuck"]["bikes"]["1"]["cases"] == 3


async def test_the_first_day_after_the_last_is_refused(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    with pytest.raises(ValueError, match="comes after"):
        await forecast_scores.score_forecast_days(
            session_factory,
            first_day=DAY,
            last_day=DAY - datetime.timedelta(days=1),
            stations=[STATION],
            out_dir=tmp_path,
        )


async def test_the_usual_hours_ahead_match_the_kind_of_day_and_need_all_3_hours(
    session_factory: SessionFactory,
) -> None:
    """The clock is Saturday 28 Nov 08:00 UTC: its 3 hours end at 09, 10 and 11 UTC.

    SKEW's history has a Saturday (21 Nov, 20 pick-ups an hour) and a Friday (27 Nov, 6
    an hour) at those hours: a weekend clock reads the Saturday, and never the 100 an hour
    of the hours after the clock. GAP has the same Saturday but for its last hour, so it
    has no usual value at all (no averages forecast), not a list of 2 hours or a
    filled-in hour. NO_PICKUPS was empty and NO_RETURNS full for a whole hour, so that side has no
    usual value: either side missing is None too. A clock whose hours run past the
    calendar has no usual value at all.
    """
    gap, no_pickups, no_returns = 59, 60, 61
    seen_all_hour = {"readings_got": 60}
    await save_calendar(session_factory, datetime.date(2026, 11, 20), 9)
    await _save_hours(
        session_factory,
        [
            *(station_hour(SKEW, utc(11, 21, hour), pickups=20) for hour in (9, 10, 11)),
            *(station_hour(SKEW, utc(11, 27, hour), pickups=6) for hour in (9, 10, 11)),
            *(station_hour(SKEW, utc(11, 28, hour), pickups=100) for hour in (9, 10, 11)),
            *(station_hour(gap, utc(11, 21, hour), pickups=20) for hour in (9, 10)),
            *(
                station_hour(station, utc(11, 21, hour), pickups=20)
                for hour in (9, 10, 11)
                for station in (no_pickups, no_returns)
            ),
        ],
    )
    async with session_factory() as session, session.begin():
        for station, side in ((no_pickups, "readings_empty"), (no_returns, "readings_full")):
            await session.execute(
                sqlalchemy.update(StationHour)
                .where(StationHour.station_id == station, StationHour.ts == utc(11, 21, 10))
                .values({side: 60, **seen_all_hour})
            )
    async with session_factory() as session:
        found = await forecast_scores.usual_ahead(
            session, [SKEW, gap, no_pickups, no_returns], utc(11, 28, 8)
        )
        past_the_calendar = await forecast_scores.usual_ahead(session, [SKEW], utc(11, 28, 23))
    assert found == {
        SKEW: [HourRiders(20.0, 0.0)] * 3,
        gap: None,
        no_pickups: None,
        no_returns: None,
    }
    assert past_the_calendar == {SKEW: None}


async def test_live_accuracy_scores_only_forecasts_made_live_on_the_days_whose_3_hours_are_built(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 12, 12), 5)
    made_live = utc(12, 15, 8)
    await _build(session_factory, clocks=[made_live], run_kind=tables.RunKind.LIVE)
    # Made live on a day the live set didn't run: not part of its score.
    await _build(session_factory, clocks=[utc(12, 14, 8)], run_kind=tables.RunKind.LIVE)
    # A replay's forecast at a live-week clock: never part of the live score.
    # (Both at a second station, so their hours don't overwrite the first's.)
    await _build(session_factory, clocks=[utc(12, 15, 12)], station_id=OTHER)
    # Made live, but its third hour is not built yet.
    await _build(
        session_factory, clocks=[utc(12, 15, 11)], station_id=OTHER, run_kind=tables.RunKind.LIVE
    )

    found = await forecast_scores.live_accuracy(
        session_factory, [STATION, OTHER], days={datetime.date(2026, 12, 15)}, built=utc(12, 15, 13)
    )

    assert found is not None
    assert [found.whole["bikes"][str(step)]["timestral"] for step in (1, 2, 3)] == [2, 2, 2]
    made = [hour[1] for hour in found.whole["ranges"]["bikes"]]
    assert made == [made_live.isoformat()]
