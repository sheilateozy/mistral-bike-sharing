"""Live flows: the collector keeps `flows_15min` growing from the raw minute files."""

import datetime
import random as random_module
from collections.abc import Sequence

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.support.fakes import MemoryObjectStore
from tests.support.feeds import put_status, status_entry
from velib.collector.feeds.stations import status_name
from velib.collector.tables import fifteen_minutes, live_flows, rider_flows
from velib.shared.database_tables import Flow

UTC = datetime.UTC
MINUTE = datetime.timedelta(minutes=1)
QUARTER = datetime.timedelta(minutes=15)
MARK = datetime.datetime(2026, 12, 12, 14, 0, tzinfo=UTC)
# The job's own beat for MARK: seven minutes after it.
BEAT = MARK + 7 * MINUTE
GODARD = 213688169
NATION = 4294967301  # station ids can pass 32 bits

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Columns = tuple[int, int, int, int, int]


def at(hour: int, minute: int, second: int = 0) -> datetime.datetime:
    """A time on the test day, in UTC."""
    return datetime.datetime(2026, 12, 12, hour, minute, second, tzinfo=UTC)


def holding(bikes: int, station_id: int = GODARD) -> dict[str, object]:
    """A status entry for a station that holds `bikes` bikes."""
    return status_entry(station_id, mechanical=bikes, ebikes=0, docks=40, last_reported=None)


async def put_minutes(
    store: MemoryObjectStore, start: datetime.datetime, counts: Sequence[int | None]
) -> None:
    """One raw file a minute from `start`, GODARD holding each of `counts`; None skips a minute."""
    for index, bikes in enumerate(counts):
        if bikes is not None:
            await put_status(store, start + MINUTE * index, [holding(bikes)])


async def table(session_factory: SessionFactory) -> dict[tuple[int, datetime.datetime], Columns]:
    """Every `flows_15min` row as (pickups, returns, truck_in, truck_out, steps), by (station, mark)."""
    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(Flow))).all()
    return {
        (row.station_id, row.ts): (
            row.pickups,
            row.returns,
            row.truck_in,
            row.truck_out,
            row.steps,
        )
        for row in found
    }


async def run(
    store: MemoryObjectStore, session_factory: SessionFactory, beat: datetime.datetime
) -> None:
    """One run of the timer job at `beat`."""
    await live_flows.keep_up(beat, store=store, session_factory=session_factory)


async def test_a_mark_gets_the_pickups_and_returns_of_its_own_fifteen_minutes(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # 13:45 is the last reading of the mark before; 13:46 to 14:00 belong to 14:00.
    counts = [10, 9, 9, 7, 8, 8, 8, 13, 13, 13, 13, 13, 13, 13, 13, 12, 11]
    await put_minutes(store, at(13, 45), counts)

    await run(store, session_factory, BEAT)

    # Falls: 10→9, 9→7, 13→12 (the 14:01 fall is the next mark's). Rises: 7→8, 8→13.
    assert await table(session_factory) == {(GODARD, MARK): (4, 6, 0, 0, 15)}


async def test_a_van_visit_across_the_mark_edge_is_in_the_truck_columns_of_both_marks(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # A van takes 6 bikes at 13:59 and 6 more at 14:01: 12 in two minutes. Read one
    # mark at a time without the minutes after it, the 13:59 fall looks like riders.
    await put_minutes(store, at(13, 57), [20, 20, 14, None, 8, 8])

    await run(store, session_factory, BEAT)
    assert await table(session_factory) == {(GODARD, MARK): (0, 0, 0, 6, 2)}

    await run(store, session_factory, BEAT + QUARTER)
    assert await table(session_factory) == {
        (GODARD, MARK): (0, 0, 0, 6, 2),
        (GODARD, MARK + QUARTER): (0, 0, 0, 6, 2),
    }


async def test_a_van_visit_that_began_before_the_window_is_still_seen(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # 13:44 belongs to the 13:45 mark; the visit runs on into the 14:00 mark.
    await put_minutes(store, at(13, 43), [3, 9, None, 15, 15])
    async with session_factory() as session, session.begin():
        session.add(
            Flow(
                station_id=GODARD,
                ts=at(13, 45),
                pickups=0,
                returns=0,
                truck_in=6,
                truck_out=0,
                steps=1,
            )
        )

    await run(store, session_factory, BEAT)

    assert (await table(session_factory))[GODARD, MARK] == (0, 0, 6, 0, 2)


@pytest.mark.parametrize(
    ("beat", "built"),
    [
        (MARK + MINUTE, False),  # tidy's beat: the five minutes after the mark aren't over
        (MARK + 6 * MINUTE + datetime.timedelta(seconds=59), False),
        (BEAT, True),  # five minutes after, plus two for the last file to land
    ],
)
async def test_a_mark_is_built_only_once_the_minutes_after_it_have_been_fetched(
    store: MemoryObjectStore,
    session_factory: SessionFactory,
    beat: datetime.datetime,
    built: bool,
) -> None:
    await put_minutes(store, at(13, 50), [5, 4, 4])

    await run(store, session_factory, beat)

    assert ((GODARD, MARK) in await table(session_factory)) is built


async def test_it_starts_after_the_newest_row_and_never_rewrites_that_row(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # The 13:45 row stands for loaded history: the raw files would give other numbers.
    await put_minutes(store, at(13, 40), [9, 8, 7, 6, 5, 4, 3])
    async with session_factory() as session, session.begin():
        session.add(
            Flow(
                station_id=GODARD,
                ts=at(13, 45),
                pickups=70,
                returns=71,
                truck_in=72,
                truck_out=73,
                steps=15,
            )
        )

    await run(store, session_factory, BEAT)

    assert await table(session_factory) == {
        (GODARD, at(13, 45)): (70, 71, 72, 73, 15),
        (GODARD, MARK): (1, 0, 0, 0, 1),
    }


async def test_one_run_fills_every_missing_mark_and_a_mark_without_readings_gets_no_row(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_minutes(store, at(12, 50), [5, 4])  # mark 13:00
    await put_minutes(store, at(13, 40), [5, 5, 7])  # mark 13:45
    await put_minutes(store, at(13, 55), [7, 6])  # mark 14:00
    async with session_factory() as session, session.begin():
        session.add(
            Flow(
                station_id=GODARD,
                ts=at(12, 45),
                pickups=0,
                returns=0,
                truck_in=0,
                truck_out=0,
                steps=15,
            )
        )

    with structlog.testing.capture_logs() as logs:
        await run(store, session_factory, BEAT)

    found = await table(session_factory)
    assert found == {
        (GODARD, at(12, 45)): (0, 0, 0, 0, 15),
        (GODARD, at(13, 0)): (1, 0, 0, 0, 1),
        (GODARD, at(13, 45)): (0, 2, 0, 0, 2),
        (GODARD, MARK): (1, 0, 0, 0, 1),
    }
    built = [(line["mark"], line["rows"]) for line in logs if line["event"] == "flows_built"]
    assert built == [
        (at(13, 0).isoformat(), 1),
        (at(13, 15).isoformat(), 0),
        (at(13, 30).isoformat(), 0),
        (at(13, 45).isoformat(), 1),
        (MARK.isoformat(), 1),
    ]


async def test_an_empty_table_starts_at_the_oldest_raw_file(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_minutes(store, at(13, 20), [5, 4])
    await put_minutes(store, at(13, 50), [4, 6])

    await run(store, session_factory, BEAT)

    assert await table(session_factory) == {
        (GODARD, at(13, 30)): (1, 0, 0, 0, 1),
        (GODARD, MARK): (0, 2, 0, 0, 1),
    }


async def test_an_empty_table_and_an_empty_bucket_do_nothing(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run(store, session_factory, BEAT)

    assert await table(session_factory) == {}


async def test_the_rows_are_the_same_as_one_call_over_all_the_readings(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # Three marks with a gap, riders at two stations and a van visit on a mark edge:
    # built one mark at a time, the rows must equal the history loader's single call.
    godard = [10, 9, 9, 12, 12, 11, None, None, None, None, None, None, None, 4, 4, 9, 15, 15, 14]
    nation = [30, 30, 29, 29, 29, 31, 31, 31, 31, 31, 30, 30, 30, 30, 30, 30, 30, 19, 19]
    start = at(13, 43)
    for index, (godard_bikes, nation_bikes) in enumerate(zip(godard, nation, strict=True)):
        entries = [holding(nation_bikes, NATION)]
        if godard_bikes is not None:
            entries.append(holding(godard_bikes))
        await put_status(store, start + MINUTE * index, entries)
    names = await store.list_names("")
    readings = [
        reading
        for name in names
        if (reading := await fifteen_minutes._read_reading(store, name)) is not None
    ]
    expected = rider_flows.flow_rows(readings, at(13, 45), at(14, 15))

    await run(store, session_factory, at(14, 22))

    assert await table(session_factory) == {
        (row["station_id"], row["ts"]): tuple(
            row[column] for column in ("pickups", "returns", "truck_in", "truck_out", "steps")
        )
        for row in expected
    }
    assert any(row["truck_in"] or row["truck_out"] for row in expected)


async def test_a_second_run_changes_nothing(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_minutes(store, at(13, 50), [5, 4, 4, 9])
    await run(store, session_factory, BEAT)
    first = await table(session_factory)

    await run(store, session_factory, BEAT)

    assert await table(session_factory) == first == {(GODARD, MARK): (1, 5, 0, 0, 3)}


async def test_a_corrupt_file_is_skipped_and_the_rest_still_count(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_minutes(store, at(13, 50), [5, None, 3])
    await store.create(status_name(at(13, 51)), b"not gzip")

    with structlog.testing.capture_logs() as logs:
        await run(store, session_factory, BEAT)

    assert await table(session_factory) == {(GODARD, MARK): (2, 0, 0, 0, 1)}
    assert [line["event"] for line in logs if line["log_level"] == "error"] == [
        "status_file_invalid"
    ]


async def test_a_failure_on_a_later_mark_keeps_the_marks_already_built(
    store: MemoryObjectStore,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await put_minutes(store, at(13, 35), [5, 4])
    await put_minutes(store, at(13, 50), [4, 6])
    real = rider_flows.flow_rows

    def broken_after_1345(
        readings: object, first: datetime.datetime, last: datetime.datetime
    ) -> list[dict[str, object]]:
        if first > at(13, 45):
            raise RuntimeError("flows are broken")
        return real(readings, first, last)  # ty: ignore[invalid-argument-type] # the test passes them through untouched

    monkeypatch.setattr(rider_flows, "flow_rows", broken_after_1345)

    with pytest.raises(RuntimeError, match="flows are broken"):
        await run(store, session_factory, BEAT)

    assert await table(session_factory) == {(GODARD, at(13, 45)): (1, 0, 0, 0, 1)}


async def test_a_van_visit_that_ends_at_the_far_end_of_the_minutes_after_is_seen(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # The longest visit that reaches back into the mark: it starts one second
    # before 14:00 and its last reading is exactly five minutes later.
    await put_status(store, at(13, 59, 59), [holding(20)])
    await put_status(store, at(14, 0, 0), [holding(14)])
    await put_status(store, at(14, 4, 59), [holding(8)])

    await run(store, session_factory, BEAT)

    assert await table(session_factory) == {(GODARD, MARK): (0, 0, 0, 6, 1)}


async def test_a_change_from_a_reading_five_minutes_before_the_window_counts(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # The first reading of the 14:00 window, compared with one exactly 5 minutes
    # older: the oldest reading a mark can need.
    await put_status(store, at(13, 40, 1), [holding(9)])
    await put_status(store, at(13, 45, 1), [holding(7)])
    async with session_factory() as session, session.begin():
        session.add(
            Flow(
                station_id=GODARD,
                ts=at(13, 45),
                pickups=0,
                returns=0,
                truck_in=0,
                truck_out=0,
                steps=1,
            )
        )

    await run(store, session_factory, BEAT)

    assert (await table(session_factory))[GODARD, MARK] == (2, 0, 0, 0, 1)


async def test_a_van_visit_that_began_five_minutes_before_the_window_is_seen(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # 12 bikes arrive between 13:40:02 and 13:45:01, one second under five minutes.
    await put_status(store, at(13, 40, 2), [holding(3)])
    await put_status(store, at(13, 44, 0), [holding(9)])
    await put_status(store, at(13, 45, 1), [holding(15)])
    async with session_factory() as session, session.begin():
        session.add(
            Flow(
                station_id=GODARD,
                ts=at(13, 45),
                pickups=0,
                returns=0,
                truck_in=6,
                truck_out=0,
                steps=1,
            )
        )

    await run(store, session_factory, BEAT)

    assert (await table(session_factory))[GODARD, MARK] == (0, 0, 6, 0, 1)


@pytest.mark.parametrize("seed", range(8))
async def test_random_readings_give_the_same_rows_as_one_call_over_all_of_them(
    store: MemoryObjectStore, session_factory: SessionFactory, seed: int
) -> None:
    # Two hours of readings at uneven gaps, with rider changes, van-sized jumps and
    # stations that skip readings. Built one mark at a time from the store, the
    # rows must equal one `flow_rows` call that sees every reading at once.
    random = random_module.Random(seed)  # noqa: S311 - test data, not a secret
    stamp = at(12, 0)
    bikes = dict.fromkeys((GODARD, NATION, 77), 30)
    while stamp < at(14, 5):
        stamp += datetime.timedelta(seconds=random.choice([1, 30, 58, 60, 61, 120, 299, 300, 301]))
        for station_id in bikes:
            change = random.choice([0, 0, 0, 1, -1, 2, -3, 5, -6, 11, -12])
            bikes[station_id] = max(0, bikes[station_id] + change)
        entries = [holding(count, station_id) for station_id, count in bikes.items()]
        await put_status(store, stamp, random.sample(entries, random.choice([2, 3, 3, 3])))
    names = await store.list_names("")
    readings = [
        reading
        for name in names
        if (reading := await fifteen_minutes._read_reading(store, name)) is not None
    ]
    expected = rider_flows.flow_rows(readings, at(12, 15), MARK)

    await run(store, session_factory, BEAT)

    assert await table(session_factory) == {
        (row["station_id"], row["ts"]): tuple(
            row[column] for column in ("pickups", "returns", "truck_in", "truck_out", "steps")
        )
        for row in expected
    }


async def test_a_row_too_big_for_its_column_is_dropped_and_later_marks_still_build(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    # A broken station swings between 0 and the biggest count the feed may send,
    # twice in one mark: the total doesn't fit the column.
    most = 2**31 - 1
    for index, godard_bikes in enumerate([0, most, 0, most, 0]):
        await put_status(
            store, at(13, 50) + MINUTE * index, [holding(godard_bikes), holding(5 + index, NATION)]
        )
    await put_status(store, at(14, 5), [holding(4), holding(9, NATION)])
    await put_status(store, at(14, 6), [holding(3), holding(9, NATION)])

    with structlog.testing.capture_logs() as logs:
        await run(store, session_factory, BEAT + QUARTER)

    assert await table(session_factory) == {
        (NATION, MARK): (0, 4, 0, 0, 4),
        (GODARD, MARK + QUARTER): (1, 0, 0, 0, 1),
        (NATION, MARK + QUARTER): (0, 0, 0, 0, 1),
    }
    dropped = [line for line in logs if line["event"] == "flow_row_unstorable"]
    assert [(line["station_id"], line["mark"]) for line in dropped] == [(GODARD, str(MARK))]
