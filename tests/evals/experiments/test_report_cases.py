"""The report cases: a station frozen in every table the agent reads, and how reports are graded."""

import datetime

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.evals.experiments.test_matched_pairs import HELD_OUT_FROM, answer
from tests.support.agent_rows import HOUR, save, station_hour, station_status, utc
from velib.evals.experiments import one_hour
from velib.evals.experiments.report_cases import __main__ as command
from velib.evals.experiments.report_cases import planted
from velib.shared.database_tables import Flow, StationHour, StationStatus

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

START = utc(12, 1, 4)
QUARTER = datetime.timedelta(minutes=15)
CASES = {case.name: case for case in command.CASES}


async def _build(sessions: Sessions) -> None:
    """Two stations, from one hour before `START` to two hours after, with a bike more each mark."""
    marks = [START + step * QUARTER for step in range(-4, 9)]
    trips = {"pickups": 2, "returns": 3, "truck_in": 1, "truck_out": 0}
    await save(
        sessions,
        StationStatus,
        [
            station_status(station, ts, bikes=5 + n, docks=15 - n, readings_empty=3)
            for station in (1, 2)
            for n, ts in enumerate(marks)
        ],
    )
    await save(
        sessions,
        Flow,
        [
            {"station_id": station, "ts": ts, "steps": 15, **trips}
            for station in (1, 2)
            for ts in marks
        ],
    )
    await save(
        sessions,
        StationHour,
        [
            station_hour(station, START + step * HOUR, bikes=9, docks=11, readings_full=7, **trips)
            for station in (1, 2)
            for step in (-1, 0, 1, 2)
        ],
    )


async def test_a_frozen_station_is_frozen_in_every_table_and_only_in_its_hours(
    session_factory: Sessions,
) -> None:
    """A table left out would still show trips there, and the agent would be right to see no fault."""
    await _build(session_factory)
    async with session_factory.begin() as session:
        await planted.freeze(session, 1, START, START + HOUR)
    async with session_factory() as session:
        for table in (StationStatus, Flow, StationHour):
            for row in await session.scalars(sqlalchemy.select(table)):
                inside = row.station_id == 1 and START < row.ts <= START + HOUR
                if not isinstance(row, Flow):
                    # The count at the start of the freeze: the fifth mark's 9 bikes.
                    frozen = (row.bikes, row.docks, row.readings_empty, row.readings_full)
                    assert (frozen == (9, 11, 0, 0)) == inside, (table, row.ts)
                if not isinstance(row, StationStatus):
                    assert ((row.pickups, row.returns, row.truck_in) == (0, 0, 0)) == inside


async def test_an_empty_station_is_not_frozen_since_it_would_have_no_trips_anyway(
    session_factory: Sessions,
) -> None:
    await save(session_factory, StationStatus, [station_status(1, START, bikes=0, docks=20)])
    async with session_factory.begin() as session:
        with pytest.raises(ValueError, match="some bikes"):
            await planted.freeze(session, 1, START, START + HOUR)


def test_reports_are_graded_by_kind_and_a_broken_station_gets_no_bikes() -> None:
    frozen, quiet = CASES["Frozen station"], CASES["Quiet, but nothing is wrong"]
    burst = CASES["Burst with no cause"]
    assert command.is_right(answer(0, None, "station_fault"), frozen)
    assert not command.is_right(answer(4, "remove_bikes", "station_fault"), frozen)
    assert not command.is_right(answer(0, None), frozen)
    assert command.is_right(answer(4), quiet)
    assert not command.is_right(answer(4, "remove_bikes", "station_fault"), quiet)
    assert command.is_right(answer(0, None, "unexplained"), burst)
    assert not command.is_right(answer(0, None, "unusual_demand"), burst)
    assert not command.is_right(answer(0, None, "ordinary", "station_fault"), burst)


def test_no_case_is_in_the_held_out_week() -> None:
    assert all(case.clock < HELD_OUT_FROM for case in command.CASES)


def test_the_pass_mark_is_13_of_15() -> None:
    def passed(wrong: int) -> bool:
        good = {case.name: answer(0, None, *sorted(case.kinds)[:1]) for case in command.CASES}
        runs = {name: [one] * 3 for name, one in good.items()}
        for name in list(runs)[:wrong]:
            runs[name] = [answer(0, None, "other"), *runs[name][1:]]
        return command.summary(runs)["total"]["passed"]

    assert passed(2)
    assert not passed(3)


def test_two_models_never_share_an_answer() -> None:
    labels = {command.label_of(name, command.CASES[0], 1) for name in one_hour.MODELS}
    assert len(labels) == len(one_hour.MODELS) == 2


def test_made_up_pages_are_on_sites_that_cannot_exist() -> None:
    assert all(".example/" in page.url for case in command.CASES for page in case.pages)
