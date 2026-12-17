"""Tidy: turn the raw minute status files into one row per station per 15-minute mark."""

import datetime
import gzip

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.support.fakes import MemoryObjectStore
from tests.support.feeds import put_status, status_entry
from velib.collector.feeds.stations import status_name
from velib.collector.tables import fifteen_minutes
from velib.shared.database_tables import StationStatus

MARK = datetime.datetime(2026, 12, 12, 14, 0, tzinfo=datetime.UTC)
GODARD = 213688169
NATION = 4294967301  # station ids can pass 32 bits

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def at(hour: int, minute: int, second: int = 0) -> datetime.datetime:
    """A time on the test day, in UTC."""
    return datetime.datetime(2026, 12, 12, hour, minute, second, tzinfo=datetime.UTC)


def godard(*, mechanical: int, ebikes: int = 0, docks: int = 20, **flags: int) -> dict[str, object]:
    """A status entry for the Godard station, reported just before the mark."""
    return status_entry(
        GODARD,
        mechanical=mechanical,
        ebikes=ebikes,
        docks=docks,
        last_reported=MARK - datetime.timedelta(minutes=3),
        **flags,
    )


async def rows(
    session_factory: SessionFactory,
) -> dict[tuple[int, datetime.datetime], StationStatus]:
    """Every `station_status_15min` row, by (station id, mark)."""
    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(StationStatus))).all()
    return {(row.station_id, row.ts): row for row in found}


async def build(
    store: MemoryObjectStore, session_factory: SessionFactory, mark: datetime.datetime
) -> int:
    """Build one mark with the test store and database."""
    return await fifteen_minutes.build_mark(mark, store=store, session_factory=session_factory)


async def test_the_snapshot_is_the_newest_reading_not_an_average(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 47), [godard(mechanical=3, docks=30)])
    await put_status(store, at(13, 59, 12), [godard(mechanical=4, ebikes=1, docks=28)])
    await put_status(store, at(13, 52), [godard(mechanical=10, ebikes=10, docks=13)])

    assert await build(store, session_factory, MARK) == 1

    row = (await rows(session_factory))[GODARD, MARK]
    assert row.reading_at == at(13, 59, 12)
    assert (row.bikes, row.docks, row.mechanical, row.ebikes) == (5, 28, 4, 1)
    assert (row.is_installed, row.is_renting, row.is_returning) == (True, True, True)
    assert row.last_reported == MARK - datetime.timedelta(minutes=3)
    assert row.is_dead is False
    assert (row.readings_got, row.readings_empty, row.readings_full) == (3, 0, 0)


async def test_a_reading_at_the_mark_counts_for_it_and_one_15_minutes_earlier_does_not(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 45), [godard(mechanical=2)])
    await put_status(store, at(14, 0), [godard(mechanical=8)])

    await build(store, session_factory, MARK)
    await build(store, session_factory, at(13, 45))

    built = await rows(session_factory)
    assert (built[GODARD, MARK].bikes, built[GODARD, MARK].readings_got) == (8, 1)
    assert built[GODARD, MARK].reading_at == MARK
    assert (built[GODARD, at(13, 45)].bikes, built[GODARD, at(13, 45)].readings_got) == (2, 1)


async def test_the_counts_cover_every_reading_in_the_window(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    for minute in range(15):
        empty = minute < 9
        await put_status(
            store,
            at(13, 46) + datetime.timedelta(minutes=minute),
            [godard(mechanical=0 if empty else 2)],
        )

    await build(store, session_factory, MARK)

    row = (await rows(session_factory))[GODARD, MARK]
    assert (row.readings_got, row.readings_empty, row.readings_full) == (15, 9, 0)
    assert row.bikes == 2


async def test_a_full_station_is_counted_as_full(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 50), [godard(mechanical=35, docks=0)])
    await put_status(store, at(13, 55), [godard(mechanical=34, docks=1)])

    await build(store, session_factory, MARK)

    row = (await rows(session_factory))[GODARD, MARK]
    assert (row.readings_got, row.readings_empty, row.readings_full) == (2, 0, 1)


async def test_a_snapshot_more_than_5_minutes_old_leaves_the_counts_blank(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    nation = status_entry(NATION, mechanical=1, ebikes=0, docks=0, last_reported=at(13, 50))
    await put_status(store, at(13, 50), [godard(mechanical=4), nation])
    await put_status(store, at(13, 54), [godard(mechanical=4), nation])
    await put_status(store, at(13, 59), [godard(mechanical=4)])

    assert await build(store, session_factory, MARK) == 2

    built = await rows(session_factory)
    stale = built[NATION, MARK]
    assert stale.reading_at == at(13, 54)
    assert (stale.bikes, stale.docks, stale.mechanical, stale.ebikes) == (None, None, None, None)
    assert (stale.readings_got, stale.readings_empty, stale.readings_full) == (2, 0, 2)
    assert (stale.is_installed, stale.is_renting, stale.is_returning) == (True, True, True)
    assert stale.last_reported == at(13, 50)
    assert built[GODARD, MARK].bikes == 4


async def test_a_snapshot_exactly_5_minutes_old_is_still_used(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 55), [godard(mechanical=6)])

    await build(store, session_factory, MARK)

    assert (await rows(session_factory))[GODARD, MARK].bikes == 6


async def test_a_switched_off_station_keeps_its_flags_as_published(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(
        store, at(13, 58), [godard(mechanical=0, docks=0, installed=0, renting=0, returning=0)]
    )

    await build(store, session_factory, MARK)

    row = (await rows(session_factory))[GODARD, MARK]
    assert (row.is_installed, row.is_renting, row.is_returning) == (False, False, False)
    assert (row.bikes, row.docks) == (0, 0)
    assert (row.readings_empty, row.readings_full) == (1, 1)


async def test_a_station_silent_for_over_24_hours_or_never_reporting_is_dead(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    silent = MARK - datetime.timedelta(hours=24, seconds=1)
    just_in_time = MARK - datetime.timedelta(hours=24)
    entries = [
        status_entry(1, mechanical=1, ebikes=0, docks=1, last_reported=silent),
        status_entry(2, mechanical=1, ebikes=0, docks=1, last_reported=None),
        status_entry(3, mechanical=1, ebikes=0, docks=1, last_reported=just_in_time),
    ]
    del entries[1]["last_reported"]
    entries.append(status_entry(4, mechanical=1, ebikes=0, docks=1, last_reported=None))
    await put_status(store, at(13, 58), entries)

    await build(store, session_factory, MARK)

    built = await rows(session_factory)
    assert (built[1, MARK].is_dead, built[1, MARK].last_reported) == (True, silent)
    assert (built[2, MARK].is_dead, built[2, MARK].last_reported) == (True, None)
    assert (built[3, MARK].is_dead, built[3, MARK].last_reported) == (False, just_in_time)
    assert (built[4, MARK].is_dead, built[4, MARK].last_reported) == (True, None)


async def test_a_missing_bike_type_counts_as_zero(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    entry = godard(mechanical=0, ebikes=3)
    entry["num_bikes_available_types"] = [{"ebike": 3}]
    await put_status(store, at(13, 58), [entry])

    await build(store, session_factory, MARK)

    row = (await rows(session_factory))[GODARD, MARK]
    assert (row.bikes, row.mechanical, row.ebikes) == (3, 0, 3)


async def test_an_empty_window_writes_nothing_and_never_copies_an_older_value(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 40), [godard(mechanical=4)])

    with structlog.testing.capture_logs() as logs:
        assert await build(store, session_factory, MARK) == 0

    assert await rows(session_factory) == {}
    [line] = [line for line in logs if line["event"] == "mark_built"]
    assert (line["rows"], line["readings"]) == (0, 0)


async def test_a_corrupt_file_is_skipped_and_logged_and_the_rest_still_count(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 50), [godard(mechanical=4)])
    await put_status(store, at(13, 58), [godard(mechanical=5)])
    not_gzip = status_name(at(13, 55))
    await store.create(not_gzip, b"<html>not a feed</html>")
    wrong_shape = status_name(at(13, 59))
    await store.create(wrong_shape, gzip.compress(b'{"data": {"stations": [{"id": 1}]}}'))

    with structlog.testing.capture_logs() as logs:
        await build(store, session_factory, MARK)

    row = (await rows(session_factory))[GODARD, MARK]
    assert (row.bikes, row.readings_got, row.reading_at) == (5, 2, at(13, 58))
    invalid = [line for line in logs if line["event"] == "status_file_invalid"]
    assert [(line["name"], line["log_level"]) for line in invalid] == [
        (not_gzip, "error"),
        (wrong_shape, "error"),
    ]
    [built] = [line for line in logs if line["event"] == "mark_built"]
    assert (built["rows"], built["readings"]) == (1, 2)


async def test_building_a_mark_again_updates_its_rows_without_duplicating_them(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 50), [godard(mechanical=4)])
    await build(store, session_factory, MARK)
    await put_status(store, at(13, 57), [godard(mechanical=1)])

    await build(store, session_factory, MARK)

    built = await rows(session_factory)
    assert list(built) == [(GODARD, MARK)]
    assert (built[GODARD, MARK].bikes, built[GODARD, MARK].readings_got) == (1, 2)


async def test_tidy_on_an_empty_table_rebuilds_from_the_oldest_raw_file_and_skips_gaps(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 20), [godard(mechanical=1)])  # mark 13:30
    await put_status(store, at(13, 40), [godard(mechanical=2)])  # mark 13:45
    # No files at all for the 14:00 mark.
    await put_status(store, at(14, 15), [godard(mechanical=3)])  # mark 14:15
    await put_status(store, at(14, 15, 1), [godard(mechanical=9)])  # mark 14:30: not closed yet

    # A start-up run, at no particular beat.
    await fifteen_minutes.tidy(at(14, 23, 17), store=store, session_factory=session_factory)

    built = await rows(session_factory)
    assert sorted(ts for _, ts in built) == [at(13, 30), at(13, 45), at(14, 15)]
    assert [built[GODARD, ts].bikes for ts in (at(13, 30), at(13, 45))] == [None, 2]
    assert built[GODARD, at(14, 15)].bikes == 3


async def test_tidy_builds_only_the_marks_after_the_newest_row(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 25), [godard(mechanical=1)])  # mark 13:30
    await put_status(store, at(13, 44), [godard(mechanical=2)])  # mark 13:45
    await put_status(store, at(13, 58), [godard(mechanical=3)])  # mark 14:00
    await build(store, session_factory, at(13, 45))

    await fifteen_minutes.tidy(at(14, 1), store=store, session_factory=session_factory)

    built = await rows(session_factory)
    assert sorted(ts for _, ts in built) == [at(13, 45), MARK]
    assert built[GODARD, MARK].bikes == 3


async def test_tidy_with_an_empty_bucket_does_nothing(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await fifteen_minutes.tidy(at(14, 1), store=store, session_factory=session_factory)

    assert await rows(session_factory) == {}


@pytest.mark.parametrize(
    "not_a_mark", [at(14, 7), at(14, 0, 30), MARK + datetime.timedelta(microseconds=1)]
)
async def test_build_mark_rejects_a_time_that_is_not_on_a_quarter_hour(
    store: MemoryObjectStore, session_factory: SessionFactory, not_a_mark: datetime.datetime
) -> None:
    with pytest.raises(ValueError, match="quarter hour"):
        await build(store, session_factory, not_a_mark)


async def test_tidy_rebuilds_the_newest_mark_so_a_late_file_still_counts(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 50), [godard(mechanical=4)])
    await fifteen_minutes.tidy(at(14, 1), store=store, session_factory=session_factory)
    # The fetch at 14:01 saved a copy stamped 14:00 after tidy listed the window.
    await put_status(store, at(14, 0), [godard(mechanical=7)])

    await fifteen_minutes.tidy(at(14, 1, 40), store=store, session_factory=session_factory)

    built = await rows(session_factory)
    assert list(built) == [(GODARD, MARK)]
    assert (built[GODARD, MARK].readings_got, built[GODARD, MARK].bikes) == (2, 7)
    assert built[GODARD, MARK].reading_at == MARK


async def test_one_bad_station_entry_skips_only_that_station_in_that_file(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    no_types = status_entry(NATION, mechanical=1, ebikes=0, docks=3, last_reported=at(13, 50))
    no_types["num_bikes_available_types"] = None
    in_milliseconds = status_entry(3, mechanical=1, ebikes=0, docks=3, last_reported=at(13, 50))
    in_milliseconds["last_reported"] = int(at(13, 50).timestamp()) * 1000
    await put_status(store, at(13, 50), [godard(mechanical=4), no_types, in_milliseconds])
    await put_status(store, at(13, 58), [godard(mechanical=5)])
    bad_file = status_name(at(13, 50))

    with structlog.testing.capture_logs() as logs:
        assert await build(store, session_factory, MARK) == 1

    built = await rows(session_factory)
    assert list(built) == [(GODARD, MARK)]
    assert built[GODARD, MARK].readings_got == 2
    [line] = [line for line in logs if line["event"] == "status_entry_invalid"]
    assert (line["log_level"], line["name"], line["skipped"]) == ("warning", bad_file, 2)


async def test_a_mark_whose_window_crosses_midnight_reads_both_days(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    midnight = datetime.datetime(2026, 12, 13, tzinfo=datetime.UTC)
    await put_status(store, at(23, 50), [godard(mechanical=1)])
    await put_status(store, midnight, [godard(mechanical=2)])
    await put_status(store, midnight + datetime.timedelta(seconds=1), [godard(mechanical=9)])

    await build(store, session_factory, midnight)

    row = (await rows(session_factory))[GODARD, midnight]
    assert (row.readings_got, row.bikes, row.reading_at) == (2, 2, midnight)


async def test_tidy_on_an_empty_table_starts_at_a_mark_when_the_oldest_file_is_stamped_on_it(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 30), [godard(mechanical=1)])
    await put_status(store, at(13, 31), [godard(mechanical=2)])

    await fifteen_minutes.tidy(at(13, 46), store=store, session_factory=session_factory)

    built = await rows(session_factory)
    assert sorted(ts for _, ts in built) == [at(13, 30), at(13, 45)]
    assert built[GODARD, at(13, 30)].readings_got == 1


async def test_a_station_listed_twice_in_one_file_is_one_reading_from_the_later_entry(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 58), [godard(mechanical=1), godard(mechanical=2)])

    await build(store, session_factory, MARK)

    row = (await rows(session_factory))[GODARD, MARK]
    assert (row.readings_got, row.bikes) == (1, 2)


async def test_an_object_whose_name_is_not_a_stamp_is_skipped_with_a_warning(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    oldest_junk = "velib/station_status/0000/notes.txt"
    in_window_junk = "velib/station_status/2026/12/12/20261212T135500.json.gz"
    await store.create(oldest_junk, b"not a feed")
    await store.create(in_window_junk, b"not a feed")
    await put_status(store, at(13, 50), [godard(mechanical=4)])

    with structlog.testing.capture_logs() as logs:
        await fifteen_minutes.tidy(at(14, 1), store=store, session_factory=session_factory)

    built = await rows(session_factory)
    assert list(built) == [(GODARD, MARK)]
    assert built[GODARD, MARK].readings_got == 1
    unreadable = [line for line in logs if line["event"] == "status_name_unreadable"]
    assert {(line["name"], line["log_level"]) for line in unreadable} == {
        (oldest_junk, "warning"),
        (in_window_junk, "warning"),
    }


def entry_with(station_id: object = NATION, **fields: object) -> dict[str, object]:
    """A status entry for another station, with `fields` overriding what the feed sent."""
    entry = status_entry(1, mechanical=1, ebikes=0, docks=3, last_reported=at(14, 10))
    return {**entry, "station_id": station_id, **fields}


async def test_entries_the_database_would_refuse_are_skipped_and_later_marks_still_build(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 58), [godard(mechanical=4)])
    await build(store, session_factory, MARK)
    refused = [
        entry_with(num_bikes_available=2**31),
        entry_with(num_docks_available=10**30),
        entry_with(num_docks_available=-5),
        entry_with(station_id=2**63),
        entry_with(station_id=-1),
        entry_with(station_id=True),
        entry_with(station_id="222"),
        entry_with(num_bikes_available_types=[{"mechanical": 2**31}]),
        entry_with(num_bikes_available_types=[{"mechanical": -1}]),
        entry_with(num_bikes_available_types=[{"ebike": 2**31 - 1}, {"ebike": 1}]),
        "not a station",
        None,
        [GODARD],
    ]
    await put_status(store, at(14, 10), [godard(mechanical=5), *refused])
    await put_status(store, at(14, 28), [godard(mechanical=6), entry_with(num_docks_available=0)])

    with structlog.testing.capture_logs() as logs:
        await fifteen_minutes.tidy(at(14, 31), store=store, session_factory=session_factory)

    built = await rows(session_factory)
    assert sorted(built) == [
        (GODARD, MARK),
        (GODARD, at(14, 15)),
        (GODARD, at(14, 30)),
        (NATION, at(14, 30)),
    ]
    assert built[GODARD, at(14, 15)].readings_got == 1
    assert (built[NATION, at(14, 30)].docks, built[NATION, at(14, 30)].readings_full) == (0, 1)
    [line] = [line for line in logs if line["event"] == "status_entry_invalid"]
    assert (line["name"], line["skipped"]) == (status_name(at(14, 10)), len(refused))


async def test_rebuilding_a_mark_whose_raw_files_are_gone_leaves_its_rows_untouched(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await put_status(store, at(13, 58), [godard(mechanical=4)])
    await build(store, session_factory, MARK)
    store.objects.clear()

    await fifteen_minutes.tidy(at(14, 1), store=store, session_factory=session_factory)

    built = await rows(session_factory)
    assert list(built) == [(GODARD, MARK)]
    assert (built[GODARD, MARK].bikes, built[GODARD, MARK].readings_got) == (4, 1)
