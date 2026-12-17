"""Hourly roll-up: the collector builds the hourly tables from the 15-minute tables."""

import datetime
from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from velib.collector.tables import hourly
from velib.shared import database
from velib.shared.database_tables import (
    Base,
    Flow,
    NetworkHour,
    StationHour,
    StationNeighbour,
    StationNeighboursHour,
    StationStatus,
)

UTC = datetime.UTC
QUARTER = datetime.timedelta(minutes=15)
HOUR = datetime.timedelta(hours=1)
GODARD = 213688169
NATION = 4294967301  # station ids can pass 32 bits
BASTILLE = 17
OBERKAMPF = 18
VOLTAIRE = 19

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Row = dict[str, Any]


def at(hour: int, minute: int = 0, day: int = 12) -> datetime.datetime:
    """A time in December 2026, in UTC."""
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def status(station_id: int, ts: datetime.datetime, **changed: object) -> Row:
    """A `station_status_15min` row: a station in service, with bikes and free docks all 15 minutes."""
    return {
        "station_id": station_id,
        "ts": ts,
        "reading_at": ts,
        "bikes": 5,
        "docks": 20,
        "mechanical": 3,
        "ebikes": 2,
        "is_installed": True,
        "is_renting": True,
        "is_returning": True,
        "last_reported": ts,
        "is_dead": False,
        "readings_got": 15,
        "readings_empty": 0,
        "readings_full": 0,
    } | changed


def flow(station_id: int, ts: datetime.datetime, pickups: int = 0, returns: int = 0) -> Row:
    """A `flows_15min` row with no van moves."""
    return {
        "station_id": station_id,
        "ts": ts,
        "pickups": pickups,
        "returns": returns,
        "truck_in": 0,
        "truck_out": 0,
        "steps": 15,
    }


def quiet_hour(station_id: int, end: datetime.datetime, **changed: object) -> list[Row]:
    """The four status rows of the hour that ends at `end`, all alike but for their mark."""
    return [status(station_id, end - QUARTER * back, **changed) for back in range(4)]


def quiet_flows(station_id: int, end: datetime.datetime, pickups: int = 0) -> list[Row]:
    """The four flow rows of the hour that ends at `end`, each with `pickups` pickups."""
    return [flow(station_id, end - QUARTER * back, pickups) for back in range(4)]


async def save(session_factory: SessionFactory, model: type[Base], rows: Sequence[Row]) -> None:
    """Upsert `rows` into `model`'s table, as the collector's own jobs do."""
    async with session_factory() as session, session.begin():
        await database.upsert(session, model, rows)


async def run(session_factory: SessionFactory) -> None:
    """One run of the timer job. The job reads the tables, not the clock, so any beat will do."""
    await hourly.keep_up(at(23, 59, day=31), session_factory=session_factory)


async def table(session_factory: SessionFactory, model: type[Base]) -> dict[Any, Row]:
    """Every row of `model`'s table, each as its non-key columns, by primary key."""
    keys = [column.name for column in sqlalchemy.inspect(model).primary_key]
    async with session_factory() as session:
        found = (await session.execute(sqlalchemy.select(model.__table__))).mappings().all()
    return {
        tuple(row[key] for key in keys) if len(keys) > 1 else row[keys[0]]: {
            name: value for name, value in row.items() if name not in keys
        }
        for row in found
    }


async def row_versions(session_factory: SessionFactory, model: type[Base]) -> Mapping[Any, Any]:
    """Each row's `xmin`, by primary key: it changes whenever Postgres rewrites the row."""
    keys = list(sqlalchemy.inspect(model).primary_key)
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(*keys, sqlalchemy.literal_column("xmin").label("version"))
        )
        return {tuple(row[:-1]): row[-1] for row in found}


# A station-hour with every 15-minute row in place and nothing going on.
QUIET: Row = {
    "flow_marks": 4,
    "pickups": 0,
    "returns": 0,
    "truck_in": 0,
    "truck_out": 0,
    "status_marks": 4,
    "readings_got": 60,
    "readings_empty": 0,
    "readings_full": 0,
    "bikes": 5,
    "docks": 20,
    "mechanical": 3,
    "ebikes": 2,
    "is_installed": True,
    "is_renting": True,
    "is_returning": True,
    "is_dead": False,
    "marks_out_of_service": 0,
}


async def test_an_hour_is_built_from_the_four_marks_that_end_inside_it(
    session_factory: SessionFactory,
) -> None:
    # 13:00 closes the hour before; 13:15 to 14:00 are the 14:00 hour; 14:15 opens the next.
    marks = [at(13), at(13, 15), at(13, 30), at(13, 45), at(14), at(14, 15)]
    await save(
        session_factory,
        StationStatus,
        [
            status(
                NATION,
                mark,
                bikes=10 + index,
                docks=30 + index,
                mechanical=6 + index,
                ebikes=4,
                readings_got=10 + index,
                readings_empty=1 + index,
                readings_full=2 * index,
            )
            for index, mark in enumerate(marks)
        ],
    )
    await save(
        session_factory,
        Flow,
        [
            {
                "station_id": NATION,
                "ts": mark,
                "pickups": 10**index,
                "returns": 2 * 10**index,
                "truck_in": 3 * 10**index,
                "truck_out": 4 * 10**index,
                "steps": 15,
            }
            for index, mark in enumerate(marks)
        ],
    )

    await run(session_factory)

    # The 15:00 hour isn't built: the 15-minute tables have only reached 14:15.
    assert await table(session_factory, StationHour) == {
        (NATION, at(13)): {
            "flow_marks": 1,
            "pickups": 1,
            "returns": 2,
            "truck_in": 3,
            "truck_out": 4,
            "status_marks": 1,
            "readings_got": 10,
            "readings_empty": 1,
            "readings_full": 0,
            "bikes": 10,
            "docks": 30,
            "mechanical": 6,
            "ebikes": 4,
            "is_installed": True,
            "is_renting": True,
            "is_returning": True,
            "is_dead": False,
            "marks_out_of_service": 0,
        },
        (NATION, at(14)): {
            "flow_marks": 4,
            "pickups": 11110,
            "returns": 22220,
            "truck_in": 33330,
            "truck_out": 44440,
            "status_marks": 4,
            "readings_got": 11 + 12 + 13 + 14,
            "readings_empty": 2 + 3 + 4 + 5,
            "readings_full": 2 + 4 + 6 + 8,
            # The snapshot is the 14:00 row's, not a sum and not another mark's.
            "bikes": 14,
            "docks": 34,
            "mechanical": 10,
            "ebikes": 4,
            "is_installed": True,
            "is_renting": True,
            "is_returning": True,
            "is_dead": False,
            "marks_out_of_service": 0,
        },
    }


async def test_an_hour_waits_until_both_15_minute_tables_have_reached_its_end(
    session_factory: SessionFactory,
) -> None:
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(13)))
    await save(session_factory, Flow, quiet_flows(GODARD, at(13)))
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14)))
    await save(session_factory, Flow, quiet_flows(GODARD, at(14))[1:])  # 14:00 isn't in yet

    await run(session_factory)
    assert set(await table(session_factory, StationHour)) == {(GODARD, at(13))}

    await save(session_factory, Flow, [flow(GODARD, at(14))])
    await run(session_factory)
    assert set(await table(session_factory, StationHour)) == {(GODARD, at(13)), (GODARD, at(14))}


async def test_an_hour_waits_for_the_status_rows_too(session_factory: SessionFactory) -> None:
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14))[1:])
    await save(session_factory, Flow, quiet_flows(GODARD, at(14)))

    await run(session_factory)

    assert await table(session_factory, StationHour) == {}


async def test_missing_15_minute_rows_are_counted_and_never_filled_in(
    session_factory: SessionFactory,
) -> None:
    # GODARD: status at three marks but not on the hour, and no flow row at all.
    await save(
        session_factory,
        StationStatus,
        [status(GODARD, mark, readings_got=14) for mark in (at(13, 15), at(13, 30), at(13, 45))],
    )
    # NATION: two flow rows and no status row.
    await save(session_factory, Flow, [flow(NATION, at(13, 30), 3, 1), flow(NATION, at(14), 4, 2)])
    # BASTILLE has every row, so both tables have reached 14:00.
    await save(session_factory, StationStatus, quiet_hour(BASTILLE, at(14)))
    await save(session_factory, Flow, quiet_flows(BASTILLE, at(14)))

    await run(session_factory)

    snapshot = ("bikes", "docks", "mechanical", "ebikes")
    flags = ("is_installed", "is_renting", "is_returning", "is_dead")
    no_snapshot = dict.fromkeys((*snapshot, *flags))
    assert await table(session_factory, StationHour) == {
        (GODARD, at(14)): QUIET
        | no_snapshot
        | {
            "flow_marks": 0,
            "pickups": None,
            "returns": None,
            "truck_in": None,
            "truck_out": None,
            "status_marks": 3,
            "readings_got": 42,
        },
        (NATION, at(14)): QUIET
        | no_snapshot
        | {"flow_marks": 2, "pickups": 7, "returns": 3, "status_marks": 0, "readings_got": 0},
        (BASTILLE, at(14)): QUIET,
    }


async def test_the_snapshot_copies_a_blank_count_and_the_flags_of_the_hour_mark(
    session_factory: SessionFactory,
) -> None:
    # On the hour the newest reading was stale, so tidy left the counts blank; the
    # station also said it was not renting, and had gone a day without reporting.
    rows = quiet_hour(GODARD, at(14))
    rows[0] |= {
        "bikes": None,
        "docks": None,
        "mechanical": None,
        "ebikes": None,
        "is_renting": False,
        "is_dead": True,
    }
    await save(session_factory, StationStatus, rows)
    await save(session_factory, Flow, quiet_flows(GODARD, at(14)))

    await run(session_factory)

    assert await table(session_factory, StationHour) == {
        (GODARD, at(14)): QUIET
        | {
            "bikes": None,
            "docks": None,
            "mechanical": None,
            "ebikes": None,
            "is_renting": False,
            "is_dead": True,
            "marks_out_of_service": 1,
        }
    }


async def test_each_out_of_service_flag_counts_its_mark_once(
    session_factory: SessionFactory,
) -> None:
    # GODARD: a different flag is down, alone, at each of three marks.
    rows = quiet_hour(GODARD, at(14))
    rows[1] |= {"is_installed": False}
    rows[2] |= {"is_renting": False}
    rows[3] |= {"is_returning": False}
    # NATION: all three flags down at one mark is still one mark.
    closed_once = quiet_hour(NATION, at(14))
    closed_once[1] |= {"is_installed": False, "is_renting": False, "is_returning": False}
    await save(session_factory, StationStatus, rows + closed_once)
    await save(session_factory, Flow, quiet_flows(GODARD, at(14)) + quiet_flows(NATION, at(14)))

    await run(session_factory)

    assert await table(session_factory, StationHour) == {
        (GODARD, at(14)): QUIET | {"marks_out_of_service": 3},
        (NATION, at(14)): QUIET | {"marks_out_of_service": 1},
    }


async def test_four_counts_at_the_integer_limit_still_add_up(
    session_factory: SessionFactory,
) -> None:
    # `flows_15min` holds INTEGER counts, and the feed may send absurd ones. An hour
    # whose sum didn't fit would fail on every run, and no later hour would be built.
    biggest = 2**31 - 1
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14)))
    await save(
        session_factory,
        Flow,
        [
            row
            | {"pickups": biggest, "returns": biggest, "truck_in": biggest, "truck_out": biggest}
            for row in quiet_flows(GODARD, at(14))
        ],
    )

    await run(session_factory)

    total = 4 * biggest
    assert await table(session_factory, StationHour) == {
        (GODARD, at(14)): QUIET
        | {"pickups": total, "returns": total, "truck_in": total, "truck_out": total}
    }
    assert await table(session_factory, NetworkHour) == {
        at(14): {
            "stations": 1,
            "flow_marks": 4,
            "pickups": total,
            "returns": total,
            "truck_in": total,
            "truck_out": total,
        }
    }


async def test_an_empty_table_is_filled_from_the_first_15_minute_mark_on(
    session_factory: SessionFactory,
) -> None:
    # Hours spread over four days: more than one day's batch, with one hour on each
    # side of a batch edge (the first batch runs from 12 Dec 10:00 to 13 Dec 09:00).
    hours = [at(10), at(9, day=13), at(10, day=13), at(22, day=15)]
    for hour in hours:
        await save(session_factory, StationStatus, [status(GODARD, hour - QUARTER)])
        await save(session_factory, Flow, [flow(GODARD, hour - QUARTER, pickups=1)])
    # The tables have reached 16 Dec 00:15, so 15 Dec 22:00 is a finished hour.
    await save(session_factory, StationStatus, [status(NATION, at(0, 15, day=16))])
    await save(session_factory, Flow, [flow(NATION, at(0, 15, day=16))])

    with structlog.testing.capture_logs() as logs:
        await run(session_factory)

    assert set(await table(session_factory, StationHour)) == {(GODARD, hour) for hour in hours}
    assert set(await table(session_factory, NetworkHour)) == set(hours)
    # One line per day's batch that wrote a row; the third day has no rows at all.
    assert [
        (line["first"], line["last"], line["new_hours"], line["station_rows"]) for line in logs
    ] == [
        ("2026-12-12T10:00:00+00:00", "2026-12-13T09:00:00+00:00", 24, 2),
        ("2026-12-13T10:00:00+00:00", "2026-12-14T09:00:00+00:00", 24, 1),
        ("2026-12-15T10:00:00+00:00", "2026-12-16T00:00:00+00:00", 15, 1),
    ]


async def test_nothing_is_built_while_the_15_minute_tables_are_empty(
    session_factory: SessionFactory,
) -> None:
    await run(session_factory)
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14)))
    await run(session_factory)

    assert await table(session_factory, StationHour) == {}


async def test_the_network_row_adds_up_every_station_with_flow_rows(
    session_factory: SessionFactory,
) -> None:
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14)))
    await save(session_factory, StationStatus, quiet_hour(NATION, at(14)))
    await save(session_factory, StationStatus, quiet_hour(BASTILLE, at(14)))  # no flow rows
    await save(
        session_factory,
        Flow,
        [
            {
                "station_id": GODARD,
                "ts": at(14) - QUARTER * back,
                "pickups": 1,
                "returns": 20,
                "truck_in": 300,
                "truck_out": 4000,
                "steps": 15,
            }
            for back in range(4)
        ],
    )
    await save(
        session_factory,
        Flow,
        [
            {
                "station_id": NATION,
                "ts": at(14),
                "pickups": 5,
                "returns": 60,
                "truck_in": 700,
                "truck_out": 8000,
                "steps": 15,
            }
        ],
    )

    await run(session_factory)

    assert await table(session_factory, NetworkHour) == {
        at(14): {
            "stations": 2,
            "flow_marks": 5,
            "pickups": 9,
            "returns": 140,
            "truck_in": 1900,
            "truck_out": 24000,
        }
    }


async def test_the_neighbours_row_adds_up_the_stations_within_300_metres(
    session_factory: SessionFactory,
) -> None:
    # Around GODARD: NATION at 120 m, BASTILLE at exactly 300 m, OBERKAMPF just past
    # 300 m, and VOLTAIRE at 50 m with no row this hour.
    distances = {NATION: 120.0, BASTILLE: 300.0, OBERKAMPF: 300.5, VOLTAIRE: 50.0}
    await save(
        session_factory,
        StationNeighbour,
        [
            pair
            for other, metres in distances.items()
            for pair in (
                {"station_id": GODARD, "neighbour_id": other, "distance_m": metres},
                {"station_id": other, "neighbour_id": GODARD, "distance_m": metres},
            )
        ],
    )
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14), readings_empty=1))
    nation = quiet_hour(NATION, at(14), readings_got=14, readings_empty=3, readings_full=0)
    nation[2] |= {"is_renting": False, "is_returning": False}
    nation[3] |= {"is_renting": False, "is_returning": False}
    await save(session_factory, StationStatus, nation)
    await save(
        session_factory,
        StationStatus,
        quiet_hour(BASTILLE, at(14), readings_got=15, readings_empty=0, readings_full=5),
    )
    await save(session_factory, StationStatus, quiet_hour(OBERKAMPF, at(14), readings_empty=15))
    await save(session_factory, Flow, quiet_flows(GODARD, at(14)))

    await run(session_factory)

    godard_alone = {
        "neighbours": 1,
        "readings_got": 60,
        "readings_empty": 4,
        "readings_full": 0,
        "neighbours_out_of_service": 0,
    }
    assert await table(session_factory, StationNeighboursHour) == {
        (GODARD, at(14)): {
            "neighbours": 2,
            "readings_got": 56 + 60,
            "readings_empty": 12,
            "readings_full": 20,
            # NATION was out of service at two marks: it is one station out of service.
            "neighbours_out_of_service": 1,
        },
        (NATION, at(14)): godard_alone,
        (BASTILLE, at(14)): godard_alone,
        # OBERKAMPF's only neighbour is past 300 m, and VOLTAIRE has no row this hour
        # but its neighbour GODARD does.
        (VOLTAIRE, at(14)): godard_alone,
    }


async def seed_a_changing_hour(session_factory: SessionFactory) -> None:
    """Two pairs of neighbours with a full 14:00 hour: GODARD and NATION, BASTILLE and OBERKAMPF."""
    await save(
        session_factory,
        StationNeighbour,
        [
            {"station_id": GODARD, "neighbour_id": NATION, "distance_m": 100.0},
            {"station_id": NATION, "neighbour_id": GODARD, "distance_m": 100.0},
            {"station_id": BASTILLE, "neighbour_id": OBERKAMPF, "distance_m": 100.0},
            {"station_id": OBERKAMPF, "neighbour_id": BASTILLE, "distance_m": 100.0},
        ],
    )
    for station_id in (GODARD, NATION, BASTILLE, OBERKAMPF):
        await save(session_factory, StationStatus, quiet_hour(station_id, at(14)))
        await save(session_factory, Flow, quiet_flows(station_id, at(14), pickups=1))


async def test_a_late_change_to_the_newest_hour_is_picked_up_and_nothing_else_is_rewritten(
    session_factory: SessionFactory,
) -> None:
    await seed_a_changing_hour(session_factory)
    await run(session_factory)
    before = {
        model: await row_versions(session_factory, model)
        for model in (StationHour, StationNeighboursHour, NetworkHour)
    }

    # Tidy rebuilds the newest mark 15 minutes later, and GODARD's 14:00 row comes
    # out different in every column the hour reads. Its flows change as well.
    await save(
        session_factory,
        StationStatus,
        [
            status(
                GODARD,
                at(14),
                bikes=0,
                docks=33,
                mechanical=0,
                ebikes=0,
                is_installed=False,
                is_renting=False,
                is_returning=False,
                is_dead=True,
                readings_got=16,
                readings_empty=7,
                readings_full=2,
            )
        ],
    )
    await save(
        session_factory,
        Flow,
        [
            {
                "station_id": GODARD,
                "ts": at(14),
                "pickups": 6,
                "returns": 7,
                "truck_in": 8,
                "truck_out": 9,
                "steps": 15,
            }
        ],
    )
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.delete(Flow).where(Flow.station_id == GODARD, Flow.ts == at(13, 15))
        )
        await session.execute(
            sqlalchemy.delete(StationStatus).where(
                StationStatus.station_id == GODARD, StationStatus.ts == at(13, 30)
            )
        )
    await run(session_factory)

    assert (await table(session_factory, StationHour))[GODARD, at(14)] == {
        "flow_marks": 3,
        "pickups": 8,
        "returns": 7,
        "truck_in": 8,
        "truck_out": 9,
        "status_marks": 3,
        "readings_got": 46,
        "readings_empty": 7,
        "readings_full": 2,
        "bikes": 0,
        "docks": 33,
        "mechanical": 0,
        "ebikes": 0,
        "is_installed": False,
        "is_renting": False,
        "is_returning": False,
        "is_dead": True,
        "marks_out_of_service": 1,
    }
    # NATION's neighbour is GODARD, so its neighbours row follows.
    assert (await table(session_factory, StationNeighboursHour))[NATION, at(14)] == {
        "neighbours": 1,
        "readings_got": 46,
        "readings_empty": 7,
        "readings_full": 2,
        "neighbours_out_of_service": 1,
    }
    assert await table(session_factory, NetworkHour) == {
        at(14): {
            "stations": 4,
            "flow_marks": 15,
            "pickups": 20,
            "returns": 7,
            "truck_in": 8,
            "truck_out": 9,
        }
    }
    # Only the rows that came out different were written again.
    after = {model: await row_versions(session_factory, model) for model in before}
    rewritten = {
        (model.__tablename__, key)
        for model in before
        for key in before[model]
        if before[model][key] != after[model][key]
    }
    assert rewritten == {
        ("station_hourly", (GODARD, at(14))),
        ("station_neighbours_hourly", (NATION, at(14))),
        ("network_hourly", (at(14),)),
    }


async def test_a_run_reads_and_writes_only_the_hours_from_the_newest_on(
    session_factory: SessionFactory,
) -> None:
    await seed_a_changing_hour(session_factory)
    await run(session_factory)
    for station_id in (GODARD, NATION):
        await save(session_factory, StationStatus, quiet_hour(station_id, at(15)))
        await save(session_factory, Flow, quiet_flows(station_id, at(15), pickups=1))
    await run(session_factory)
    before = {
        model: await table(session_factory, model)
        for model in (StationHour, StationNeighboursHour, NetworkHour)
    }

    # The 14:00 hour is no longer the newest. Its sources change, and so does its
    # own row (as a repair by hand would): the next run must leave all of it alone.
    await save(session_factory, Flow, [flow(GODARD, at(14), pickups=30)])
    changed = before[StationHour][GODARD, at(14)] | {"readings_empty": 59, "pickups": 99}
    await save(session_factory, StationHour, [{"station_id": GODARD, "ts": at(14)} | changed])
    await run(session_factory)

    assert await table(session_factory, StationHour) == before[StationHour] | {
        (GODARD, at(14)): changed
    }
    assert await table(session_factory, StationNeighboursHour) == before[StationNeighboursHour]
    assert await table(session_factory, NetworkHour) == before[NetworkHour]


async def test_a_run_that_changes_nothing_writes_nothing_and_logs_nothing(
    session_factory: SessionFactory,
) -> None:
    await seed_a_changing_hour(session_factory)
    await run(session_factory)
    before = {
        model: await row_versions(session_factory, model)
        for model in (StationHour, StationNeighboursHour, NetworkHour)
    }

    with structlog.testing.capture_logs() as logs:
        await run(session_factory)

    assert {model: await row_versions(session_factory, model) for model in before} == before
    assert logs == []


async def test_each_run_logs_what_it_built_for_the_alert_to_count(
    session_factory: SessionFactory,
) -> None:
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(13)))
    await save(session_factory, Flow, quiet_flows(GODARD, at(13)))
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14)))
    await save(session_factory, Flow, quiet_flows(GODARD, at(14)))

    with structlog.testing.capture_logs() as first_run:
        await run(session_factory)
    # A third hour arrives, and a late change to the 14:00 hour with it.
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(15)))
    await save(session_factory, Flow, quiet_flows(GODARD, at(15)))
    await save(session_factory, Flow, [flow(GODARD, at(14), pickups=2)])
    with structlog.testing.capture_logs() as second_run:
        await run(session_factory)
    # Only a late change: no new hour.
    await save(session_factory, Flow, [flow(GODARD, at(15), pickups=3)])
    with structlog.testing.capture_logs() as third_run:
        await run(session_factory)

    built = {
        "event": "hours_built",
        "log_level": "info",
        "neighbour_rows": 0,
    }
    assert first_run == [
        built
        | {
            "first": "2026-12-12T13:00:00+00:00",
            "last": "2026-12-12T14:00:00+00:00",
            "new_hours": 2,
            "station_rows": 2,
            "network_rows": 2,
        }
    ]
    assert second_run == [
        built
        | {
            "first": "2026-12-12T14:00:00+00:00",
            "last": "2026-12-12T15:00:00+00:00",
            "new_hours": 1,
            "station_rows": 2,
            "network_rows": 2,
        }
    ]
    assert third_run == [
        built
        | {
            "first": "2026-12-12T15:00:00+00:00",
            "last": "2026-12-12T15:00:00+00:00",
            "new_hours": 0,
            "station_rows": 1,
            "network_rows": 1,
        }
    ]


async def test_a_run_steps_aside_while_the_other_copy_is_building(
    session_factory: SessionFactory, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await save(session_factory, StationStatus, quiet_hour(GODARD, at(14)))
    await save(session_factory, Flow, quiet_flows(GODARD, at(14)))

    # The other copy is in the middle of its own build: it holds the build lock.
    async with engine.connect() as other_copy:
        await other_copy.execute(
            sqlalchemy.select(sqlalchemy.func.pg_advisory_xact_lock(hourly.BUILD_LOCK))
        )
        await run(session_factory)
        assert await table(session_factory, StationHour) == {}

    await run(session_factory)
    assert set(await table(session_factory, StationHour)) == {(GODARD, at(14))}
