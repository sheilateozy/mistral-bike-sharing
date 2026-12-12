"""The station history backfill: archive snapshots become the rows the collector would build."""

import datetime
import pathlib
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.archive_files import (
    Snapshot,
    Station,
    github_rows,
    write_github,
    write_github_rows,
    write_hugging_face,
)
from tests.fakes import MemoryObjectStore
from tests.feeds import put_status, status_entry
from velib import db
from velib.backfill import archives, stations
from velib.collector import tidy
from velib.models import BackfillLog, StationStatus

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

UTC = datetime.UTC
GODARD = 213688169
NATION = 4294967301  # station ids can pass 32 bits
# Far after every test snapshot, so the "collector's first mark" cut-off keeps everything.
LATER = datetime.datetime(2026, 12, 12, 10, 45, tzinfo=UTC)
MINUTE = datetime.timedelta(minutes=1)


def nov(day: int, hour: int, minute: int, second: int = 0) -> datetime.datetime:
    """A UTC time in November 2026, when only the Hugging Face archive is used."""
    return datetime.datetime(2026, 11, day, hour, minute, second, tzinfo=UTC)


def octo(day: int, hour: int, minute: int, second: int = 0) -> datetime.datetime:
    """A UTC time in October 2026."""
    return datetime.datetime(2026, 10, day, hour, minute, second, tzinfo=UTC)


def station(
    station_id: int,
    stamp: datetime.datetime,
    *,
    mechanical: int | None,
    ebikes: int | None = 0,
    docks: int = 20,
    reported_ago: datetime.timedelta = 3 * MINUTE,
    renting: bool = True,
) -> Station:
    """A station in the snapshot stamped `stamp`, last heard from `reported_ago` before it."""
    return Station(
        station_id,
        mechanical=mechanical,
        ebikes=ebikes,
        docks=docks,
        last_reported=stamp - reported_ago,
        renting=renting,
    )


async def table(session_factory: SessionFactory) -> dict[tuple[int, datetime.datetime], dict]:
    """Every `station_status_15min` row as a dict of its columns, by (station id, mark)."""
    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(StationStatus))).all()
    return {
        (row.station_id, row.ts): {
            column.name: getattr(row, column.name) for column in StationStatus.__table__.columns
        }
        for row in found
    }


async def log_rows(session_factory: SessionFactory) -> list[BackfillLog]:
    """Every `backfill_log` row, oldest first."""
    async with session_factory() as session:
        return list(
            (await session.scalars(sqlalchemy.select(BackfillLog).order_by(BackfillLog.id))).all()
        )


async def backfill(
    root: pathlib.Path,
    session_factory: SessionFactory,
    first: datetime.date,
    last: datetime.date | None = None,
    *,
    before: datetime.datetime = LATER,
) -> int:
    """Backfill the UTC days `first` to `last` from the archives under `root`."""
    return await stations.backfill_stations(
        root, first, last or first, before=before, session_factory=session_factory
    )


async def test_backfilled_rows_equal_the_rows_the_collector_builds_from_the_same_readings(
    store: MemoryObjectStore, session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # Two stations over four marks: a normal window, an empty and a full station, a station
    # that stopped renting, one never heard from for a day, a window whose newest reading is
    # too old for a snapshot, and a window that crosses Paris midnight (23:00 UTC), where
    # the archive starts a new file.
    snapshots: list[Snapshot] = [
        (
            nov(10, 22, 31),
            [station(GODARD, nov(10, 22, 31), mechanical=3, ebikes=2, docks=0)],
        ),
        (
            nov(10, 22, 44, 30),
            [
                station(GODARD, nov(10, 22, 44, 30), mechanical=0, ebikes=0, docks=25),
                station(
                    NATION,
                    nov(10, 22, 44, 30),
                    mechanical=7,
                    reported_ago=datetime.timedelta(hours=30),
                ),
            ],
        ),
        (nov(10, 22, 52), [station(GODARD, nov(10, 22, 52), mechanical=4, renting=False)]),
        (nov(10, 22, 59, 30), [station(GODARD, nov(10, 22, 59, 30), mechanical=5)]),
        (nov(10, 23, 0), [station(GODARD, nov(10, 23, 0), mechanical=6, ebikes=1)]),
        (nov(10, 23, 1), [station(GODARD, nov(10, 23, 1), mechanical=8)]),
        (nov(10, 23, 20), [station(GODARD, nov(10, 23, 20), mechanical=9)]),
    ]
    for stamp, entries in snapshots:
        await put_status(
            store,
            stamp,
            [
                status_entry(
                    entry.station_id,
                    mechanical=entry.mechanical or 0,
                    ebikes=entry.ebikes or 0,
                    docks=entry.docks,
                    last_reported=entry.last_reported,
                    renting=int(entry.renting),
                )
                for entry in entries
            ],
        )
    for mark in (nov(10, 22, 45), nov(10, 23, 0), nov(10, 23, 15), nov(10, 23, 30)):
        await tidy.build_mark(mark, store=store, session_factory=session_factory)
    from_the_collector = await table(session_factory)
    assert len(from_the_collector) == 5
    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.delete(StationStatus))

    write_hugging_face(tmp_path, snapshots)
    inserted = await backfill(tmp_path, session_factory, datetime.date(2026, 11, 10))

    assert inserted == 5
    assert await table(session_factory) == from_the_collector
    # Spot values, so the test doesn't only compare the code with itself.
    stale = from_the_collector[GODARD, nov(10, 23, 30)]
    assert (stale["reading_at"], stale["bikes"], stale["docks"]) == (nov(10, 23, 20), None, None)
    midnight = from_the_collector[GODARD, nov(10, 23, 0)]
    assert (midnight["bikes"], midnight["mechanical"], midnight["ebikes"]) == (7, 6, 1)
    assert midnight["readings_got"] == 3
    assert from_the_collector[NATION, nov(10, 22, 45)]["is_dead"] is True


async def test_a_snapshot_without_the_bike_type_split_is_left_out(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(
        tmp_path,
        [
            (nov(10, 13, 50), [station(GODARD, nov(10, 13, 50), mechanical=4, ebikes=1)]),
            (nov(10, 13, 58), [station(GODARD, nov(10, 13, 58), mechanical=None, ebikes=None)]),
        ],
    )

    await backfill(tmp_path, session_factory, datetime.date(2026, 11, 10))

    row = (await table(session_factory))[GODARD, nov(10, 14, 0)]
    # The 13:58 snapshot isn't counted and isn't the snapshot: the row is the 13:50 reading,
    # which is too old for counts.
    assert (row["readings_got"], row["reading_at"]) == (1, nov(10, 13, 50))
    assert (row["bikes"], row["mechanical"], row["ebikes"]) == (None, None, None)


async def test_the_github_archive_gives_bikes_as_the_two_types_added_and_one_reading_per_stamp(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    first = [(octo(20, 13, 52), [station(GODARD, octo(20, 13, 52), mechanical=2, ebikes=3)])]
    second = [(octo(20, 13, 57), [station(GODARD, octo(20, 13, 57), mechanical=0, ebikes=0)])]
    # The archive holds a second download under the 13:57 stamp, with other counts. The
    # collector saves a stamp once and keeps the first file, so only the first download counts.
    again = [(octo(20, 13, 57), [station(GODARD, octo(20, 13, 57), mechanical=9, ebikes=9)])]
    write_github_rows(
        tmp_path,
        [
            *github_rows(first, fetch_delay=datetime.timedelta(seconds=9)),
            *github_rows(again, fetch_delay=datetime.timedelta(seconds=65)),
            *github_rows(second, fetch_delay=datetime.timedelta(seconds=5)),
        ],
    )

    await backfill(tmp_path, session_factory, datetime.date(2026, 10, 20))

    row = (await table(session_factory))[GODARD, octo(20, 14, 0)]
    # Stamped by the feed's own time, not the download time.
    assert row["reading_at"] == octo(20, 13, 57)
    assert (row["bikes"], row["mechanical"], row["ebikes"], row["docks"]) == (0, 0, 0, 20)
    assert (row["readings_got"], row["readings_empty"], row["readings_full"]) == (2, 1, 0)
    assert row["last_reported"] == octo(20, 13, 54)


async def test_marks_before_the_switch_come_from_github_and_later_ones_from_hugging_face(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    last_github_window = octo(27, 9, 43)
    first_hugging_face_window = octo(27, 9, 58)
    # Each archive says something different about both windows.
    write_github(
        tmp_path,
        [
            (moment, [station(GODARD, moment, mechanical=1)])
            for moment in (last_github_window, first_hugging_face_window)
        ],
    )
    write_hugging_face(
        tmp_path,
        [
            (moment, [station(GODARD, moment, mechanical=11)])
            for moment in (last_github_window, first_hugging_face_window)
        ],
    )

    await backfill(tmp_path, session_factory, datetime.date(2026, 10, 27))

    rows = await table(session_factory)
    assert octo(27, 10, 0) == stations.FIRST_HUGGING_FACE_MARK
    assert rows[GODARD, octo(27, 9, 45)]["bikes"] == 1
    assert rows[GODARD, octo(27, 10, 0)]["bikes"] == 11
    logged = {
        (row.source, row.first_time, row.last_time) for row in await log_rows(session_factory)
    }
    assert logged == {
        (archives.Archive.GITHUB.value, octo(27, 9, 45), octo(27, 9, 45)),
        (archives.Archive.HUGGING_FACE.value, octo(27, 10, 0), octo(27, 10, 0)),
    }


async def test_a_mark_with_no_snapshot_gets_no_rows(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(
        tmp_path,
        [
            (nov(10, 13, 58), [station(GODARD, nov(10, 13, 58), mechanical=4)]),
            (nov(10, 14, 40), [station(GODARD, nov(10, 14, 40), mechanical=5)]),
        ],
    )

    await backfill(tmp_path, session_factory, datetime.date(2026, 11, 10))

    assert sorted(mark for _, mark in await table(session_factory)) == [
        nov(10, 14, 0),
        nov(10, 14, 45),
    ]


async def test_a_row_the_collector_wrote_is_never_changed(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    live: dict[str, Any] = {
        "station_id": GODARD,
        "ts": nov(10, 14, 0),
        "reading_at": nov(10, 13, 59, 59),
        "bikes": 99,
        "docks": 1,
        "mechanical": 90,
        "ebikes": 9,
        "is_installed": True,
        "is_renting": True,
        "is_returning": True,
        "last_reported": nov(10, 13, 59),
        "is_dead": False,
        "readings_got": 15,
        "readings_empty": 0,
        "readings_full": 0,
    }
    async with session_factory() as session, session.begin():
        await db.upsert(session, StationStatus, [live])
    write_hugging_face(
        tmp_path,
        [
            (
                nov(10, 13, 58),
                [
                    station(GODARD, nov(10, 13, 58), mechanical=4),
                    station(NATION, nov(10, 13, 58), mechanical=6),
                ],
            )
        ],
    )

    inserted = await backfill(tmp_path, session_factory, datetime.date(2026, 11, 10))

    rows = await table(session_factory)
    assert inserted == 1
    assert rows[GODARD, nov(10, 14, 0)] == live
    assert rows[NATION, nov(10, 14, 0)]["bikes"] == 6
    (logged,) = await log_rows(session_factory)
    assert (logged.rows_built, logged.rows_inserted) == (2, 1)


async def test_marks_from_the_collectors_first_mark_on_are_not_backfilled(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(
        tmp_path,
        [
            (nov(10, 13, 58), [station(GODARD, nov(10, 13, 58), mechanical=4)]),
            (nov(10, 14, 10), [station(GODARD, nov(10, 14, 10), mechanical=5)]),
        ],
    )

    await backfill(tmp_path, session_factory, datetime.date(2026, 11, 10), before=nov(10, 14, 15))

    assert list(await table(session_factory)) == [(GODARD, nov(10, 14, 0))]


async def test_a_second_run_adds_nothing_and_skips_the_days_already_logged(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(
        tmp_path,
        [
            (nov(10, 13, 58), [station(GODARD, nov(10, 13, 58), mechanical=4)]),
            (nov(11, 13, 58), [station(GODARD, nov(11, 13, 58), mechanical=5)]),
        ],
    )
    days = (datetime.date(2026, 11, 10), datetime.date(2026, 11, 11))

    assert await backfill(tmp_path, session_factory, *days) == 2
    first = await table(session_factory)
    assert await backfill(tmp_path, session_factory, *days) == 0

    assert await table(session_factory) == first
    logged = await log_rows(session_factory)
    assert [(row.dataset, row.batch, row.rows_inserted) for row in logged] == [
        ("station_status_15min", "2026-11-10", 1),
        ("station_status_15min", "2026-11-11", 1),
    ]


async def test_a_day_with_no_archive_file_is_skipped_and_not_logged(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(
        tmp_path, [(nov(10, 13, 58), [station(GODARD, nov(10, 13, 58), mechanical=4)])]
    )

    assert await backfill(tmp_path, session_factory, datetime.date(2026, 11, 20)) == 0

    assert await log_rows(session_factory) == []


async def test_a_cut_off_that_is_not_on_a_quarter_hour_is_refused(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # A cut-off inside a window would build that window's mark from only part of its readings.
    with pytest.raises(ValueError, match="quarter hour"):
        await backfill(
            tmp_path, session_factory, datetime.date(2026, 11, 10), before=nov(10, 14, 7)
        )


async def test_the_midnight_mark_belongs_to_the_new_day_and_uses_the_old_days_last_readings(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(
        tmp_path,
        [
            (nov(10, 23, 50), [station(GODARD, nov(10, 23, 50), mechanical=4)]),
            (nov(10, 23, 58), [station(GODARD, nov(10, 23, 58), mechanical=5)]),
        ],
    )

    assert await backfill(tmp_path, session_factory, datetime.date(2026, 11, 10)) == 0
    assert await backfill(tmp_path, session_factory, datetime.date(2026, 11, 11)) == 1

    row = (await table(session_factory))[GODARD, nov(11, 0, 0)]
    assert (row["bikes"], row["readings_got"]) == (5, 2)
    (logged,) = await log_rows(session_factory)
    assert logged.batch == "2026-11-11"


async def test_a_day_is_read_in_slices_without_losing_or_doubling_a_reading_at_a_slice_edge(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # The day is read three hours at a time; 03:00 is where one slice ends and the next starts.
    edge = nov(10, 3, 0)
    stamps = (
        nov(10, 2, 50),
        nov(10, 2, 59, 59),
        edge,
        nov(10, 3, 0, 1),
        nov(10, 3, 14),
    )
    write_hugging_face(
        tmp_path,
        [
            (stamp, [station(GODARD, stamp, mechanical=number)])
            for number, stamp in enumerate(stamps, start=1)
        ],
    )

    await backfill(tmp_path, session_factory, datetime.date(2026, 11, 10))

    rows = await table(session_factory)
    assert set(rows) == {(GODARD, edge), (GODARD, nov(10, 3, 15))}
    assert (rows[GODARD, edge]["readings_got"], rows[GODARD, edge]["bikes"]) == (3, 3)
    after = rows[GODARD, nov(10, 3, 15)]
    assert (after["readings_got"], after["bikes"], after["reading_at"]) == (2, 5, nov(10, 3, 14))
