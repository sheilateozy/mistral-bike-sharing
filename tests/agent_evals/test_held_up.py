"""Right report, for live reports: did each report hold up in the real rows after it?"""

import datetime

import pytest
import sqlalchemy

from tests.agent_evals.test_judges import _saved_run
from tests.agent_rows import (
    SessionFactory,
    save,
    save_calendar,
    station_hour,
    station_status,
    utc,
)
from velib.agent.evals import held_up
from velib.agent.evals.held_up import Hour
from velib.agent.evals.table import Eval
from velib.models import StationHour, StationStatus


def _h(
    trips: int | None = 0,
    usual: float | None = 1.0,
    *,
    bikes: int | None = 5,
    out_of_service: bool = False,
    truck: bool = False,
) -> Hour:
    return Hour(
        trips=trips,
        usual=usual,
        bikes=bikes,
        out_of_service=out_of_service,
        truck=truck,
    )


def _day(**changed: object) -> list[Hour]:
    """24 quiet hours, each usually with 1 trip; `at_<i>` replaces hour i."""
    hours = [_h() for _ in range(24)]
    for key, hour in changed.items():
        hours[int(key.removeprefix("at_"))] = hour  # ty: ignore[invalid-assignment] # test data
    return hours


@pytest.mark.parametrize(
    ("hours", "held", "looked_at"),
    [
        # No trips until the usual trips add up to 3: it held after 3 hours.
        (_day(), True, 3),
        (_day()[:3], True, 3),
        # A trip in those hours, and the station never turned to not working.
        (_day(at_1=_h(1)), False, 3),
        # A trip, but the station's state turned to not working within 24 hours.
        (_day(at_1=_h(1), at_10=_h(out_of_service=True)), True, 3),
        # Usual trips under 3 in 24 hours, or an incomplete hour: it can't be checked.
        ([_h(usual=0.1) for _ in range(24)], None, 24),
        (_day(at_1=_h(None)), None, 2),
        (_day(at_1=_h(usual=None)), None, 2),
    ],
)
def test_a_station_fault_held_up_with_no_trips_until_3_usual_trips_or_a_closed_state(
    hours: list[Hour], held: bool | None, looked_at: int
) -> None:
    answer = held_up.check("station_fault", None, hours)

    assert answer is not None
    assert (answer.held, answer.hours) == (held, looked_at)


@pytest.mark.parametrize(
    "hours",
    [
        _day()[:2],
        # A trip came: whether the state turned is known only after 24 hours.
        _day(at_1=_h(1))[:5],
    ],
)
def test_a_station_fault_waits_until_its_hours_are_built(hours: list[Hour]) -> None:
    assert held_up.check("station_fault", None, hours) is None


@pytest.mark.parametrize(
    ("hours", "held", "looked_at"),
    [
        (_day(), True, 24),
        (_day(at_5=_h(bikes=1)), False, 24),
        # Up to the first truck move only.
        (_day(at_6=_h(truck=True), at_8=_h(bikes=0)), True, 6),
        # A truck within 3 hours of the report: it can't be checked.
        (_day(at_1=_h(truck=True)), None, 1),
        (_day(at_3=_h(bikes=None)), None, 24),
        ([_h(usual=0.1) for _ in range(24)], None, 24),
    ],
)
def test_faulty_bikes_held_up_if_the_count_never_fell_below_n(
    hours: list[Hour], held: bool | None, looked_at: int
) -> None:
    answer = held_up.check("faulty_bikes", 2, hours)

    assert answer is not None
    assert (answer.held, answer.hours) == (held, looked_at)


def test_faulty_bikes_waits_for_24_hours_or_a_truck() -> None:
    assert held_up.check("faulty_bikes", 2, _day()[:10]) is None


@pytest.mark.parametrize(
    ("hours", "held"),
    [
        ([_h(3, 5.0), _h(0, 5.0), _h(0, 5.0)], True),
        ([_h(3, 5.0), _h(1, 5.0), _h(0, 5.0)], False),
        ([_h(0, 0.5), _h(0, 0.5), _h(0, 0.5)], None),
        ([_h(0, 5.0), _h(None, 5.0), _h(0, 5.0)], None),
    ],
)
def test_access_blocked_held_up_if_trips_stayed_at_most_a_fifth_of_usual_for_3_hours(
    hours: list[Hour], held: bool | None
) -> None:
    answer = held_up.check("access_blocked", None, hours)

    assert answer is not None
    assert (answer.held, answer.hours) == (held, 3)
    assert held_up.check("access_blocked", None, hours[:2]) is None


def test_only_the_kinds_that_send_someone_out_are_checked_and_other_is_not() -> None:
    assert set(held_up.CHECKS) == {"station_fault", "faulty_bikes", "access_blocked"}
    assert held_up.check("other", None, _day()) is None


STATION = 300
CLOCK = utc(12, 15, 8)  # Tuesday 15 December, 09:00 Paris
HOUR = datetime.timedelta(hours=1)


async def _hours(session_factory: SessionFactory, station: int, last: datetime.datetime) -> None:
    """At `station`, a Monday of 2 trips an hour before CLOCK, then no trips until `last`."""
    await save_calendar(session_factory, datetime.date(2026, 12, 13), 4)
    usual = [
        station_hour(station, utc(12, 14) + datetime.timedelta(hours=hour), pickups=1, returns=1)
        for hour in range(1, 25)
    ]
    after = []
    ts = CLOCK + HOUR
    while ts <= last:
        after.append(station_hour(station, ts))
        ts += HOUR
    await save(session_factory, StationHour, usual + after)


def _report(kind: str, count: int | None = None) -> dict[str, object]:
    return {"kind": kind, "faulty_bikes_count": count, "reason": "Seen [q1]."}


async def test_each_live_run_with_a_report_gets_one_row_once_its_hours_are_built(
    session_factory: SessionFactory,
) -> None:
    await _hours(session_factory, STATION, CLOCK + 2 * HOUR)
    await _hours(session_factory, STATION + 1, CLOCK + 2 * HOUR)
    fault = await _saved_run(
        session_factory,
        1,
        run_kind="live",
        label=None,
        clock=CLOCK,
        station=STATION,
        reports=[_report("station_fault"), _report("unusual_demand")],
    )
    # Its 3 hours are not built yet: no row, it is checked by a later write.
    blocked = await _saved_run(
        session_factory,
        2,
        run_kind="live",
        label=None,
        clock=CLOCK,
        station=STATION + 1,
        reports=[_report("access_blocked")],
    )
    # Nothing that sends someone out: no row.
    await _saved_run(
        session_factory,
        3,
        run_kind="live",
        label=None,
        clock=CLOCK,
        station=STATION + 2,
        reports=[_report("other")],
    )
    # A replay's report is not a live report.
    await _saved_run(
        session_factory, 4, clock=CLOCK, station=STATION, reports=[_report("station_fault")]
    )

    assert await held_up.write_held_up_rows(session_factory) == 1
    assert await held_up.write_held_up_rows(session_factory) == 0

    async with session_factory() as session:
        rows = (
            await session.execute(
                sqlalchemy.select(Eval.agent_run_id, Eval.value, Eval.details, Eval.run_kind).where(
                    Eval.metric == "report_held_up"
                )
            )
        ).all()
    ((run, value, details, run_kind),) = rows
    assert (run, value, run_kind) == (fault, 1, "live")
    assert details is not None
    assert details["reports"] == [
        {
            "kind": "station_fault",
            "faulty_bikes_count": None,
            "held": True,
            "why": details["reports"][0]["why"],
            "hours": 2,
        }
    ]

    # Once the third hour is built, the march's report is checked too.
    await save(session_factory, StationHour, [station_hour(STATION + 1, CLOCK + 3 * HOUR)])
    assert await held_up.write_held_up_rows(session_factory) == 1
    async with session_factory() as session:
        value = await session.scalar(
            sqlalchemy.select(Eval.value).where(
                Eval.metric == "report_held_up", Eval.agent_run_id == blocked
            )
        )
    assert value == 1


@pytest.mark.parametrize(
    ("dip", "held"),
    [
        (None, True),
        # 3 bikes at one 15-minute mark between two hour ends: 5 of the 8 were fine.
        (3, False),
    ],
    ids=["count-held", "dip-between-hour-ends"],
)
async def test_faulty_bikes_reads_the_lowest_15_minute_count(
    session_factory: SessionFactory, dip: int | None, held: bool
) -> None:
    """Every hour ends at 10 bikes; with `dip`, the 14:30 mark has that many."""
    await _hours(session_factory, STATION, CLOCK + 24 * HOUR)
    marks = [CLOCK + step * datetime.timedelta(minutes=15) for step in range(1, 24 * 4 + 1)]
    dipped = CLOCK + 6 * HOUR + datetime.timedelta(minutes=30)
    await save(
        session_factory,
        StationStatus,
        [
            station_status(STATION, mark, bikes=dip if dip is not None and mark == dipped else 10)
            for mark in marks
        ],
    )
    run = await _saved_run(
        session_factory,
        1,
        run_kind="live",
        label=None,
        clock=CLOCK,
        station=STATION,
        reports=[_report("faulty_bikes", 8)],
    )

    assert await held_up.write_held_up_rows(session_factory) == 1

    async with session_factory() as session:
        details = await session.scalar(
            sqlalchemy.select(Eval.details).where(Eval.agent_run_id == run)
        )
    assert details is not None
    assert details["reports"][0]["held"] is held


async def test_faulty_bikes_with_a_15_minute_count_missing_cant_be_checked(
    session_factory: SessionFactory,
) -> None:
    await _hours(session_factory, STATION, CLOCK + 24 * HOUR)
    marks = [CLOCK + step * datetime.timedelta(minutes=15) for step in range(1, 24 * 4 + 1)]
    await save(
        session_factory,
        StationStatus,
        [
            station_status(STATION, mark, bikes=None if step == 7 else 10)
            for step, mark in enumerate(marks)
        ],
    )
    run = await _saved_run(
        session_factory,
        1,
        run_kind="live",
        label=None,
        clock=CLOCK,
        station=STATION,
        reports=[_report("faulty_bikes", 8)],
    )

    assert await held_up.write_held_up_rows(session_factory) == 1

    async with session_factory() as session:
        value = await session.scalar(sqlalchemy.select(Eval.value).where(Eval.agent_run_id == run))
    assert value is None
