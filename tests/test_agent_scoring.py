"""Scoring: the real day replayed from each starting count, and forecasts against what happened."""

import datetime
import uuid

import pytest
import sqlalchemy

from tests.agent_rows import (
    HOUR,
    SessionFactory,
    day,
    forecast_row_values,
    forecast_run,
    save,
    save_calendar,
    save_forecast,
    station_hour,
    station_status,
    utc,
)
from velib.agent import plan, plan_writer, scoring
from velib.agent.tables import Forecast, ForecastScore, Plan, PlanScore, RunKind, Target
from velib.models import StationHour, StationStatus

STATION = 213688169
# Monday 7 December 2026, 01:30 in Paris.
AS_OF = utc(12, 7, 0, 30)
MONDAY = datetime.date(2026, 12, 7)
HOURS = plan.plan_hour_ends(MONDAY)
DAY = datetime.timedelta(days=1)


async def a_reviewed_plan(session_factory: SessionFactory) -> uuid.UUID:
    """A station of 10 docks that held 2 bikes at 01:30: the draft adds 3, the review adds 6."""
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {STATION: day([5], [0])}, HOURS)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF, bikes=2, docks=8)])
    plan_run_id = await plan_writer.write_plans(
        session_factory,
        forecast_run_id=run["forecast_run_id"],
        station_ids=(STATION,),
        as_of=AS_OF,
        run_kind=RunKind.LIVE,
        label=None,
    )
    async with session_factory() as session, session.begin():
        saved = await session.get_one(Plan, (plan_run_id, STATION))
        assert saved.draft_move == 3
        saved.final_move = 6
    return plan_run_id


async def the_day_happens(session_factory: SessionFactory) -> None:
    """Save the history and the real Monday that the hand-worked scores below are built on."""
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    first = HOURS[0]
    quiet = [station_hour(STATION, hour_end) for hour_end in HOURS[2:]]
    await save(
        session_factory,
        StationHour,
        [
            # History of that hour on three working days. Wednesday: 5 pickups, Thursday: 6,
            # both seen all hour. Friday: 3 pickups in the 48 minutes with a bike.
            # Tuesday: the station was shut all hour, so its 0 pickups say nothing.
            station_hour(STATION, first - 6 * DAY, pickups=0, marks_out_of_service=4),
            station_hour(STATION, first - 5 * DAY, pickups=5),
            station_hour(STATION, first - 4 * DAY, pickups=6),
            station_hour(STATION, first - 3 * DAY, pickups=3, readings_empty=12),
            # The real Monday. Hour 1: 4 pickups, and the station sat empty for 30 minutes.
            station_hour(STATION, first, pickups=4, readings_empty=30),
            # Hour 2: 9 bikes come back. The rest of the day is quiet.
            station_hour(STATION, first + HOUR, returns=9),
            *quiet,
        ],
    )
    # At 06:00 in Paris the station really held 9 bikes.
    await save(
        session_factory, StationStatus, [station_status(STATION, first - HOUR, bikes=9, docks=1)]
    )


async def saved_scores(session_factory: SessionFactory) -> dict[str, tuple[int, float, float]]:
    """Every saved plan score: which -> (start count, no bike, no dock)."""
    async with session_factory() as session:
        found = await session.scalars(sqlalchemy.select(PlanScore))
        return {
            row.which: (row.start_count, round(row.no_bike, 9), round(row.no_dock, 9))
            for row in found
        }


@pytest.mark.parametrize(
    ("fill", "hidden_riders"),
    [
        # Riders per minute served: 5 + 6 + 3 pickups in 60 + 60 + 48 minutes is 5 an hour.
        pytest.param(scoring.Fill.PER_MINUTE_SERVED, 5 / 2, id="per_minute_served"),
        # The mean of the seen hours: 5, 6, and 3 scaled up to 3.75.
        pytest.param(scoring.Fill.SEEN_HOURS, (5 + 6 + 3.75) / 3 / 2, id="seen_hours"),
    ],
)
async def test_the_real_day_is_replayed_from_the_four_starting_counts(
    session_factory: SessionFactory, fill: scoring.Fill, hidden_riders: float
) -> None:
    plan_run_id = await a_reviewed_plan(session_factory)
    await the_day_happens(session_factory)

    scored = await scoring.score_plans(session_factory, plan_run_id=plan_run_id, fill=fill)

    # Hour 1 really had the 4 riders seen, plus the usual riders of its 30 empty minutes.
    # Monday's own hour is stamped after the plan's clock, so it is not part of "usual".
    wanted = round(4 + hidden_riders, 9)
    assert scored == 1
    assert await saved_scores(session_factory) == {
        # 9 bikes: 9 - wanted are left, and 9 more come back to 10 docks.
        "as_it_was": (9, 0.0, round(9 - wanted + 9 - 10, 9)),
        # 2 + 3 = 5 bikes: not enough for hour 1.
        "draft": (5, round(wanted - 5, 9), 0.0),
        # 2 + 6 = 8 bikes: enough, but then one dock too few.
        "final": (8, 0.0, round(8 - wanted + 9 - 10, 9)),
        # The plan code on the real day picks 7: nobody is turned away.
        "perfect": (7, 0.0, 0.0),
    }


async def test_a_day_with_an_hour_missing_is_not_scored(session_factory: SessionFactory) -> None:
    plan_run_id = await a_reviewed_plan(session_factory)
    await the_day_happens(session_factory)
    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.delete(StationHour).where(StationHour.ts == HOURS[-1]))

    scored = await scoring.score_plans(session_factory, plan_run_id=plan_run_id)

    assert scored == 0
    assert await saved_scores(session_factory) == {}


async def test_a_forecast_is_scored_against_the_model_ready_count_of_each_hour_that_happened(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    run = forecast_run(uuid.uuid4(), AS_OF)
    seen, hidden, not_yet = HOURS[0], HOURS[1], HOURS[2]
    await save_forecast(
        session_factory, run, {STATION: ([5.0, 5.0, 5.0], [1.5, 1.5, 1.5])}, [seen, hidden, not_yet]
    )
    await save(
        session_factory,
        Forecast,
        forecast_row_values(run, STATION, Target.BIKES_AVAILABLE, {seen: 12.0}),
    )
    await save(
        session_factory,
        StationHour,
        [
            station_hour(STATION, seen, pickups=4, returns=2, bikes=10),
            # Empty for 40 minutes: its pickups are hidden, its returns are not.
            station_hour(STATION, hidden, pickups=1, returns=0, readings_empty=40),
        ],
    )

    written = await scoring.score_forecasts(session_factory, forecast_run_id=run["forecast_run_id"])

    async with session_factory() as session:
        found = list(await session.scalars(sqlalchemy.select(ForecastScore)))
    assert written == 5
    assert {(row.target, row.target_ts): (row.middle, row.actual, row.error) for row in found} == {
        ("pickups", seen): (5.0, 4.0, 1.0),
        ("returns", seen): (1.5, 2.0, -0.5),
        ("bikes_available", seen): (12.0, 10.0, 2.0),
        ("pickups", hidden): (5.0, None, None),
        ("returns", hidden): (1.5, 0.0, 1.5),
    }
    assert {(row.source, row.as_of, row.run_kind, row.hours_ahead) for row in found} == {
        ("baseline", AS_OF, "live", 6),
        ("baseline", AS_OF, "live", 7),
    }
