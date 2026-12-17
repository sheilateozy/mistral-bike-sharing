"""Rider movements per station per 15 minutes, worked out from the minute readings."""

import datetime
import pathlib
from collections.abc import Sequence

import pytest
import sqlalchemy

from tests.backfill.test_stations import GODARD, LATER, NATION, nov, station
from tests.support.archive_files import Snapshot, write_hugging_face
from tests.support.bulk import SessionFactory
from velib.backfill import minute_archive
from velib.backfill.tables import flows as backfill_flows
from velib.collector.tables import rider_flows
from velib.shared.database_tables import BackfillLog, Flow

MINUTE = datetime.timedelta(minutes=1)
MARK = nov(10, 12, 15)


def minutes(start: datetime.datetime, counts: Sequence[int | None]) -> list[Snapshot]:
    """One snapshot a minute from `start`, GODARD holding each of `counts`; None skips a minute."""
    return [
        (start + MINUTE * index, [station(GODARD, start + MINUTE * index, mechanical=bikes)])
        for index, bikes in enumerate(counts)
        if bikes is not None
    ]


def rows(
    root: pathlib.Path,
    snapshots: list[Snapshot],
    first: datetime.datetime = MARK,
    last: datetime.datetime = MARK,
) -> list[dict[str, object]]:
    """The flow rows for the marks `first` to `last`, from snapshots written as an archive."""
    write_hugging_face(root, snapshots)
    readings, _ = minute_archive.readings(
        root,
        first - rider_flows.WINDOW - rider_flows.CONTEXT_BEFORE,
        last + rider_flows.CONTEXT_AFTER,
    )
    return rider_flows.flow_rows(readings, first, last)


def test_falls_are_pickups_and_rises_are_returns_in_the_marks_own_fifteen_minutes(
    tmp_path: pathlib.Path,
) -> None:
    # 12:00 is the last reading of the mark before; 12:01 to 12:15 belong to 12:15.
    counts = [10, 9, 9, 7, 8, 8, 8, 13, 13, 13, 13, 13, 13, 13, 13, 12, 11]
    snapshots = minutes(nov(10, 12, 0), counts)

    (row,) = rows(tmp_path, snapshots)

    # Falls: 10→9, 9→7, 13→12 (the 12:16 fall is the next mark's). Rises: 7→8, 8→13.
    assert row == {
        "station_id": GODARD,
        "ts": MARK,
        "pickups": 4,
        "returns": 6,
        "truck_in": 0,
        "truck_out": 0,
        "steps": 15,
    }


def test_a_station_that_did_not_move_still_gets_a_row_of_zeros(tmp_path: pathlib.Path) -> None:
    (row,) = rows(tmp_path, minutes(nov(10, 12, 0), [5] * 16))

    assert (row["pickups"], row["returns"], row["steps"]) == (0, 0, 15)


def test_ten_or_more_bikes_within_five_minutes_is_a_truck_whatever_the_step_sizes(
    tmp_path: pathlib.Path,
) -> None:
    # A van unloads 12 bikes in steps of 3 from 12:03 to 12:06; one rider leaves at 12:10.
    counts = [2, 2, 2, 5, 8, 11, 14, 14, 14, 14, 13, 13, 13, 13, 13, 13]

    (row,) = rows(tmp_path, minutes(nov(10, 12, 0), counts))

    assert (row["pickups"], row["returns"], row["truck_in"], row["truck_out"]) == (1, 0, 12, 0)


def test_one_jump_of_ten_is_a_truck_and_a_jump_of_nine_is_riders(tmp_path: pathlib.Path) -> None:
    emptied = minutes(nov(10, 12, 0), [20, 20, 10] + [10] * 13)
    busy = minutes(nov(10, 12, 0), [20, 20, 11] + [11] * 13)

    truck, riders = rows(tmp_path, emptied), rows(tmp_path / "other", busy)

    assert (truck[0]["pickups"], truck[0]["truck_out"]) == (0, 10)
    assert (riders[0]["pickups"], riders[0]["truck_out"]) == (9, 0)


def test_a_rider_going_the_other_way_during_a_truck_visit_is_still_a_rider(
    tmp_path: pathlib.Path,
) -> None:
    counts = [0, 0, 6, 5, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11]

    (row,) = rows(tmp_path, minutes(nov(10, 12, 0), counts))

    assert (row["pickups"], row["returns"], row["truck_in"]) == (1, 0, 12)


def test_ten_bikes_spread_over_more_than_five_minutes_are_riders(tmp_path: pathlib.Path) -> None:
    # One bike a minute for 12 minutes: no two readings 5 minutes apart differ by 10.
    slow = [20, 19, 18, 17, 16, 15, 14, 13, 12, 11, 10, 9, 8, 8, 8, 8]

    (row,) = rows(tmp_path, minutes(nov(10, 12, 0), slow))

    assert (row["pickups"], row["truck_out"]) == (12, 0)


def test_a_truck_visit_that_straddles_two_marks_is_a_truck_in_both(tmp_path: pathlib.Path) -> None:
    # 4 bikes at 12:14, 4 at 12:15 (mark 12:15), 4 at 12:16 (mark 12:30).
    counts = [0] * 14 + [4, 8, 12] + [12] * 14
    snapshots = minutes(nov(10, 12, 0), counts)

    first, second = rows(tmp_path, snapshots, MARK, MARK + 15 * MINUTE)

    assert (first["ts"], first["truck_in"], first["returns"]) == (MARK, 8, 0)
    assert (second["ts"], second["truck_in"], second["returns"]) == (MARK + 15 * MINUTE, 4, 0)


def test_a_change_across_a_gap_of_more_than_five_minutes_is_not_counted(
    tmp_path: pathlib.Path,
) -> None:
    # Readings stop after 12:03 and come back at 12:10, 6 bikes lower: nobody saw when.
    counts = [10, 10, 10, 9, None, None, None, None, None, None, 3, 3, 3, 3, 3, 2]

    (row,) = rows(tmp_path, minutes(nov(10, 12, 0), counts))

    assert (row["pickups"], row["steps"]) == (2, 8)


def test_a_change_across_a_short_gap_is_counted_in_the_mark_of_the_later_reading(
    tmp_path: pathlib.Path,
) -> None:
    counts = [10, 10, 10, 10, None, None, None, 7] + [7] * 8

    (row,) = rows(tmp_path, minutes(nov(10, 12, 0), counts))

    assert (row["pickups"], row["steps"]) == (3, 12)


def test_a_station_with_no_two_readings_close_enough_gets_no_row(tmp_path: pathlib.Path) -> None:
    lone = [(nov(10, 12, 7), [station(NATION, nov(10, 12, 7), mechanical=4)])]

    found = rows(tmp_path, minutes(nov(10, 12, 0), [5] * 16) + lone)

    assert [row["station_id"] for row in found] == [GODARD]


async def test_the_history_step_loads_a_days_flows_from_the_minute_archive_once(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # Readings from 23:50 the evening before, across midnight, to 00:20.
    counts = [10] * 10 + [9, 9, 9, 8, 8, 8, 8, 8, 8, 8] + [8, 9] + [9] * 9
    write_hugging_face(tmp_path, minutes(nov(9, 23, 50), counts))
    day = datetime.date(2026, 11, 10)

    first = await backfill_flows.backfill_flows(
        tmp_path, day, day, before=LATER, session_factory=session_factory
    )
    second = await backfill_flows.backfill_flows(
        tmp_path, day, day, before=LATER, session_factory=session_factory
    )

    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(Flow).order_by(Flow.ts))).all()
        logged = (await session.scalars(sqlalchemy.select(BackfillLog))).all()
    # The 00:00 mark is the new day's: its window is 23:45 to 00:00, read from the old day's file.
    assert [(row.ts, row.pickups, row.returns, row.steps) for row in found] == [
        (nov(10, 0, 0), 1, 0, 10),
        (nov(10, 0, 15), 1, 1, 15),
        (nov(10, 0, 30), 0, 0, 5),
    ]
    assert (first, second) == (3, 0)
    assert [(row.dataset, row.batch, row.rows_inserted) for row in logged] == [
        ("flows_15min", "2026-11-10", 3)
    ]


async def test_no_flows_are_built_before_the_minute_archive_starts(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    day = datetime.date(2026, 10, 20)

    added = await backfill_flows.backfill_flows(
        tmp_path, day, day, before=LATER, session_factory=session_factory
    )

    assert added == 0


def test_a_windows_first_change_starts_from_a_reading_up_to_five_minutes_before_it(
    tmp_path: pathlib.Path,
) -> None:
    # The last reading before the window is at 11:56; the next is at 12:01, three bikes lower.
    early = minutes(nov(10, 11, 56), [10])
    later = minutes(nov(10, 12, 1), [7] * 15)

    (row,) = rows(tmp_path, early + later)

    assert (row["pickups"], row["steps"]) == (3, 15)


def test_a_days_flows_do_not_depend_on_where_the_day_is_cut_into_slices(
    tmp_path: pathlib.Path,
) -> None:
    # A day is read in 3-hour slices of marks, so one slice ends with the 02:45 mark and the
    # next starts with 03:00. A van adds 3 bikes a minute from 02:43 to 02:48, across that
    # cut, and a rider leaves at 02:50. Readings run from 02:15 to 03:15.
    counts = [5] * 28 + [8, 11, 14, 17, 20, 23, 23, 22] + [22] * 25
    write_hugging_face(tmp_path, minutes(nov(10, 2, 15), counts))
    day = datetime.date(2026, 11, 10)
    readings, _ = minute_archive.readings(tmp_path, nov(9, 23, 0), nov(10, 23, 59))

    in_slices = backfill_flows.build_day(tmp_path, day, LATER)

    assert in_slices == rider_flows.flow_rows(readings, nov(10, 0, 0), nov(10, 23, 45))
    by_mark = {row["ts"]: row for row in in_slices}
    early, late = by_mark[nov(10, 2, 45)], by_mark[nov(10, 3, 0)]
    assert (early["truck_in"], early["returns"]) == (9, 0)
    assert (late["truck_in"], late["returns"], late["pickups"]) == (9, 0, 1)


def test_a_van_visit_that_ends_four_minutes_after_a_slice_edge_is_still_seen_before_it(
    tmp_path: pathlib.Path,
) -> None:
    # One bike arrives at 02:45, the last minute of a slice, and nine more at 02:49, in the
    # next slice. Only the reading at 02:49 shows that the 02:45 bike came by van.
    counts = [5] * 15 + [6, 6, 6, 6, 15] + [15] * 26
    write_hugging_face(tmp_path, minutes(nov(10, 2, 30), counts))
    readings, _ = minute_archive.readings(tmp_path, nov(9, 23, 0), nov(10, 23, 59))

    in_slices = backfill_flows.build_day(tmp_path, datetime.date(2026, 11, 10), LATER)

    assert in_slices == rider_flows.flow_rows(readings, nov(10, 0, 0), nov(10, 23, 45))
    by_mark = {row["ts"]: row for row in in_slices}
    assert (by_mark[nov(10, 2, 45)]["truck_in"], by_mark[nov(10, 2, 45)]["returns"]) == (1, 0)
    assert by_mark[nov(10, 3, 0)]["truck_in"] == 9


async def test_a_day_is_refused_while_the_archive_stops_before_the_minutes_its_last_mark_needs(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # A van brings 4 bikes at 22:58 and 8 more at 23:01. The archive cuts its files at
    # Paris midnight (23:00 UTC) and the next file is not there yet. Built now, the 4
    # bikes would be stored as rider returns, and a stored row is never changed.
    counts = [5] * 18 + [9, 9]
    write_hugging_face(tmp_path, minutes(nov(10, 22, 40), counts), goes_on=False)
    day = datetime.date(2026, 11, 10)

    with pytest.raises(minute_archive.ArchiveEndsEarlyError, match="2026-11-10T22:59"):
        await backfill_flows.backfill_flows(
            tmp_path, day, day, before=LATER, session_factory=session_factory
        )

    async with session_factory() as session:
        assert (await session.scalars(sqlalchemy.select(Flow))).all() == []
        assert (await session.scalars(sqlalchemy.select(BackfillLog))).all() == []

    # The next file arrives: the same day now loads, and the 4 bikes are the van's.
    write_hugging_face(tmp_path, minutes(nov(10, 22, 40), [*counts, 9, 17, 17, 17]))
    await backfill_flows.backfill_flows(
        tmp_path, day, day, before=LATER, session_factory=session_factory
    )

    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(Flow).order_by(Flow.ts))).all()
    assert [(row.ts, row.returns, row.truck_in) for row in found] == [
        (nov(10, 22, 45), 0, 0),
        (nov(10, 23, 0), 0, 4),
        (nov(10, 23, 15), 0, 8),
    ]


async def test_the_marks_the_archive_does_cover_load_when_before_stops_at_them(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # The archive stops at 22:59. The 22:45 mark needs readings up to 22:50, which exist.
    counts = [5] * 4 + [4] * 16
    write_hugging_face(tmp_path, minutes(nov(10, 22, 40), counts), goes_on=False)
    day = datetime.date(2026, 11, 10)

    added = await backfill_flows.backfill_flows(
        tmp_path, day, day, before=nov(10, 23, 0), session_factory=session_factory
    )

    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(Flow))).all()
    assert added == 1
    assert [(row.ts, row.pickups) for row in found] == [(nov(10, 22, 45), 1)]


async def test_the_minutes_after_the_last_mark_must_all_be_in_the_archive(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # `before` stops at the 22:45 mark, which needs every reading up to 22:50. A newest
    # reading at 22:50 does not prove that: only a later one shows 22:50 is complete.
    day = datetime.date(2026, 11, 10)
    write_hugging_face(tmp_path, minutes(nov(10, 22, 40), [5] * 11), goes_on=False)

    with pytest.raises(minute_archive.ArchiveEndsEarlyError):
        await backfill_flows.backfill_flows(
            tmp_path, day, day, before=nov(10, 23, 0), session_factory=session_factory
        )

    one_second_later = (nov(10, 22, 50, 1), [station(GODARD, nov(10, 22, 50, 1), mechanical=5)])
    write_hugging_face(
        tmp_path, [*minutes(nov(10, 22, 40), [5] * 11), one_second_later], goes_on=False
    )
    added = await backfill_flows.backfill_flows(
        tmp_path, day, day, before=nov(10, 23, 0), session_factory=session_factory
    )
    assert added == 1


async def test_the_days_before_a_refused_day_stay_loaded(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    # 9 November is whole. The archive stops at 22:59 on the 10th, before that day's end.
    whole = minutes(nov(9, 12, 0), [5, 4] + [4] * 14)
    cut_off = minutes(nov(10, 22, 40), [5] * 20)
    write_hugging_face(tmp_path, whole + cut_off, goes_on=False)

    with pytest.raises(minute_archive.ArchiveEndsEarlyError):
        await backfill_flows.backfill_flows(
            tmp_path,
            datetime.date(2026, 11, 9),
            datetime.date(2026, 11, 10),
            before=LATER,
            session_factory=session_factory,
        )

    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(Flow))).all()
        logged = (await session.scalars(sqlalchemy.select(BackfillLog))).all()
    assert [(row.ts, row.pickups) for row in found] == [(nov(9, 12, 15), 1)]
    assert [row.batch for row in logged] == ["2026-11-09"]
