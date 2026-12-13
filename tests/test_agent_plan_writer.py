"""Writing a night's plans: each station's 01:30 facts and its forecast become one saved draft."""

import datetime
import decimal
import uuid

import pytest
import sqlalchemy

from tests.agent_rows import (
    HOUR,
    Row,
    SessionFactory,
    day,
    forecast_run,
    save,
    save_forecast,
    station_status,
    utc,
)
from velib.agent import plan, plan_writer
from velib.agent.tables import Forecast, ForecastRunStatus, Plan, PlanCurve, RunKind
from velib.models import StationStatus

STATION = 213688169
OTHER = 4294967301
# Monday 7 December 2026, 01:30 in Paris.
AS_OF = utc(12, 7, 0, 30)
MONDAY = datetime.date(2026, 12, 7)
HOURS = plan.plan_hour_ends(MONDAY)
# Twelve riders want a bike in the first planned hour and nobody brings one back.
TWELVE_LEAVE = day([12], [0])
QUARTER = datetime.timedelta(minutes=15)


async def write(
    session_factory: SessionFactory,
    run_id: uuid.UUID,
    stations: tuple[int, ...] = (STATION,),
    as_of: datetime.datetime = AS_OF,
) -> uuid.UUID:
    """Write the plans of a live night and return the plan run's id."""
    return await plan_writer.write_plans(
        session_factory,
        forecast_run_id=run_id,
        station_ids=stations,
        as_of=as_of,
        run_kind=RunKind.LIVE,
        label=None,
    )


async def saved_plans(session_factory: SessionFactory) -> dict[int, Plan]:
    """Every saved plan row, by station."""
    async with session_factory() as session:
        return {row.station_id: row for row in await session.scalars(sqlalchemy.select(Plan))}


async def saved_curve(session_factory: SessionFactory, station_id: int) -> list[PlanCurve]:
    """One station's saved curve, lowest starting count first."""
    async with session_factory() as session:
        found = await session.scalars(
            sqlalchemy.select(PlanCurve)
            .where(PlanCurve.station_id == station_id)
            .order_by(PlanCurve.start_count)
        )
        return list(found)


async def test_an_open_station_gets_the_draft_built_from_its_count_and_its_forecast(
    session_factory: SessionFactory,
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {STATION: TWELVE_LEAVE}, HOURS)
    # 7 bikes and 13 free docks: the station holds 20.
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF)])

    plan_run_id = await plan_writer.write_plans(
        session_factory,
        forecast_run_id=run["forecast_run_id"],
        station_ids=(STATION,),
        as_of=AS_OF,
        run_kind=RunKind.REPLAY,
        label="rules 22 days",
    )

    saved = (await saved_plans(session_factory))[STATION]
    assert (saved.plan_run_id, saved.forecast_run_id) == (plan_run_id, run["forecast_run_id"])
    assert (saved.run_kind, saved.label) == ("replay", "rules 22 days")
    assert (saved.as_of, saved.plan_date) == (AS_OF, MONDAY)
    assert (saved.station_state, saved.docks, saved.count_at_0130) == ("open", 20, 7)
    # From 7 bikes, 5 of the 12 riders find none. 12 bikes or more turn nobody away, and
    # 12 is the nearest of those. 11 bikes turn 1 rider away: the low end of the good range.
    assert (saved.target, saved.good_low, saved.good_high) == (12, 11, 20)
    assert (saved.turned_away_at_count, saved.turned_away_at_target) == (5.0, 0.0)
    assert (saved.draft_move, saved.draft_rule) == (5, "move")
    assert (saved.anchor_drain_more, saved.anchor_fill_more) == (None, None)
    # The review has not run: its columns are empty.
    assert (saved.review, saved.final_move, saved.reason) == ("pending", None, None)
    assert (saved.agent_run_id, saved.published_at) == (None, None)

    curve = await saved_curve(session_factory, STATION)
    assert [point.start_count for point in curve] == list(range(21))
    assert [point.no_bike for point in curve] == [*range(12, 0, -1), *[0] * 9]
    assert {point.no_dock for point in curve} == {0.0}
    assert all(point.turned_away == point.no_bike + point.no_dock for point in curve)


async def test_a_station_already_in_its_good_range_gets_no_truck(
    session_factory: SessionFactory,
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {STATION: day([8], [0])}, HOURS)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF)])

    await write(session_factory, run["forecast_run_id"])

    saved = (await saved_plans(session_factory))[STATION]
    # 7 bikes for 8 riders turn 1 away: within 1 rider of the best, so nothing moves.
    assert (saved.target, saved.draft_move, saved.draft_rule) == (8, 0, "in_good_range")
    assert saved.review == "pending"


@pytest.mark.parametrize(
    "flag", ["is_installed", "is_renting", "is_returning"], ids=lambda flag: f"not_{flag[3:]}"
)
async def test_a_shut_station_gets_no_truck_no_curve_and_no_review(
    session_factory: SessionFactory, flag: str
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {OTHER: TWELVE_LEAVE}, HOURS)
    await save(
        session_factory,
        StationStatus,
        [station_status(STATION, AS_OF, **{flag: False}), station_status(OTHER, AS_OF)],
    )

    # The shut station has no forecast at all: none is needed.
    await write(session_factory, run["forecast_run_id"], stations=(STATION, OTHER))

    saved = (await saved_plans(session_factory))[STATION]
    assert (saved.station_state, saved.draft_rule, saved.draft_move) == ("shut", "shut", 0)
    assert (saved.docks, saved.count_at_0130) == (20, 7)
    assert (saved.target, saved.good_low, saved.good_high) == (None, None, None)
    assert (saved.turned_away_at_count, saved.turned_away_at_target) == (None, None)
    assert (saved.review, saved.final_move) == ("not_needed", 0)
    assert saved.reason == "No truck: the station was flagged out of service at the plan's clock."
    assert await saved_curve(session_factory, STATION) == []
    assert len(await saved_curve(session_factory, OTHER)) == 21


@pytest.mark.parametrize(
    "reading",
    [
        pytest.param(None, id="no_row_at_the_mark"),
        pytest.param({"is_dead": True}, id="not_reported_for_over_a_day"),
        pytest.param({"bikes": None, "docks": None}, id="no_fresh_count"),
    ],
)
async def test_a_silent_station_gets_no_truck_and_no_review(
    session_factory: SessionFactory, reading: dict[str, object] | None
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {STATION: TWELVE_LEAVE, OTHER: TWELVE_LEAVE}, HOURS)
    # The station reported fine a quarter of an hour earlier: that row is too old to plan from.
    rows = [station_status(STATION, AS_OF - QUARTER), station_status(OTHER, AS_OF)]
    if reading is not None:
        rows.append(station_status(STATION, AS_OF, **reading))
    await save(session_factory, StationStatus, rows)

    await write(session_factory, run["forecast_run_id"], stations=(STATION, OTHER))

    saved = (await saved_plans(session_factory))[STATION]
    assert (saved.station_state, saved.draft_rule, saved.draft_move) == ("silent", "silent", 0)
    assert (saved.docks, saved.count_at_0130, saved.target) == (None, None, None)
    assert (saved.review, saved.final_move) == ("not_needed", 0)
    assert saved.reason == "No truck: the station was not reporting at the plan's clock."
    assert await saved_curve(session_factory, STATION) == []


async def test_the_facts_are_the_quarter_hour_mark_at_or_before_the_plans_clock(
    session_factory: SessionFactory,
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {STATION: TWELVE_LEAVE}, HOURS)
    await save(
        session_factory,
        StationStatus,
        [
            station_status(STATION, AS_OF - QUARTER, bikes=1, docks=19),
            station_status(STATION, AS_OF, bikes=3, docks=17),
            # Stamped after the plan's clock: the plan must not see it.
            station_status(STATION, AS_OF + QUARTER, bikes=9, docks=11),
        ],
    )

    await write(
        session_factory, run["forecast_run_id"], as_of=AS_OF + datetime.timedelta(minutes=14)
    )

    saved = (await saved_plans(session_factory))[STATION]
    assert (saved.count_at_0130, saved.draft_move) == (3, 9)
    assert saved.as_of == AS_OF + datetime.timedelta(minutes=14)


async def test_only_the_hours_that_start_from_0600_to_1900_in_paris_are_played(
    session_factory: SessionFactory,
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    # The hour before the planned day and the hour after it are busy; the plan ignores both.
    around = [HOURS[0] - HOUR, *HOURS, HOURS[-1] + HOUR]
    pickups = [500.0, *TWELVE_LEAVE[0], 500.0]
    returns = [0.0] * 16
    await save_forecast(session_factory, run, {STATION: (pickups, returns)}, around)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF)])

    await write(session_factory, run["forecast_run_id"])

    assert (await saved_plans(session_factory))[STATION].target == 12


async def test_the_25_and_75_levels_give_the_two_anchors(session_factory: SessionFactory) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    low, high = decimal.Decimal("0.25"), decimal.Decimal("0.75")
    await save_forecast(session_factory, run, {STATION: day([6], [6])}, HOURS)
    # Low: 2 pickups and 1 return in the first hour. High: 10 pickups and 9 returns.
    await save_forecast(session_factory, run, {STATION: day([2], [1])}, HOURS, level=low)
    await save_forecast(session_factory, run, {STATION: day([10], [9])}, HOURS, level=high)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF, bikes=3, docks=2)])

    await write(session_factory, run["forecast_run_id"])

    saved = (await saved_plans(session_factory))[STATION]
    # The middle day is balanced: any count is fine, so the target is the count itself.
    assert (saved.docks, saved.count_at_0130, saved.target) == (5, 3, 3)
    # Drains more: 10 pickups against 1 return need 9 bikes, and 5 is all the station holds.
    assert saved.anchor_drain_more == 5
    # Fills more: 2 pickups against 9 returns bring 7 bikes, so the best start is empty.
    assert saved.anchor_fill_more == 0


async def test_an_open_station_with_a_forecast_hour_missing_stops_the_whole_run(
    session_factory: SessionFactory,
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {STATION: TWELVE_LEAVE, OTHER: TWELVE_LEAVE}, HOURS)
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.delete(Forecast).where(
                Forecast.station_id == OTHER,
                Forecast.target == "returns",
                Forecast.target_ts == HOURS[3],
            )
        )
    await save(
        session_factory,
        StationStatus,
        [station_status(STATION, AS_OF), station_status(OTHER, AS_OF)],
    )

    with pytest.raises(plan_writer.CannotPlan, match=rf"station {OTHER} .* 13 of its 14 planned"):
        await write(session_factory, run["forecast_run_id"], stations=(STATION, OTHER))

    assert await saved_plans(session_factory) == {}
    assert await saved_curve(session_factory, STATION) == []


async def test_a_night_with_no_reading_at_the_mark_for_any_station_is_refused(
    session_factory: SessionFactory,
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF)
    await save_forecast(session_factory, run, {STATION: TWELVE_LEAVE}, HOURS)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF - QUARTER)])

    with pytest.raises(
        plan_writer.CannotPlan, match="no station has a reading at 2026-12-07 00:30"
    ):
        await write(session_factory, run["forecast_run_id"])

    assert await saved_plans(session_factory) == {}


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        pytest.param({"status": ForecastRunStatus.FAILED}, "has status 'failed'", id="failed"),
        pytest.param({"status": ForecastRunStatus.RUNNING}, "has status 'running'", id="running"),
        pytest.param(
            {"started_at": AS_OF, "as_of": AS_OF + datetime.timedelta(minutes=1)},
            "after the plan's clock",
            id="made_after_the_plans_clock",
        ),
    ],
)
async def test_a_forecast_run_the_plan_may_not_use_is_refused(
    session_factory: SessionFactory, changed: Row, message: str
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF) | changed
    await save_forecast(session_factory, run, {STATION: TWELVE_LEAVE}, HOURS)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF)])

    with pytest.raises(plan_writer.CannotPlan, match=message):
        await write(session_factory, run["forecast_run_id"])

    assert await saved_plans(session_factory) == {}


async def test_a_forecast_run_made_before_the_plans_clock_is_used(
    session_factory: SessionFactory,
) -> None:
    run = forecast_run(uuid.uuid4(), AS_OF - datetime.timedelta(minutes=14))
    await save_forecast(session_factory, run, {STATION: TWELVE_LEAVE}, HOURS)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF)])

    await write(session_factory, run["forecast_run_id"])

    assert (await saved_plans(session_factory))[STATION].target == 12


async def test_a_forecast_run_that_does_not_exist_is_refused(
    session_factory: SessionFactory,
) -> None:
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF)])

    with pytest.raises(plan_writer.CannotPlan, match="does not exist"):
        await write(session_factory, uuid.uuid4())
