"""Backfill `station_status_15min` from the public minute archive, one UTC day at a time.

The rows are built by the collector's own tidy rule (`fifteen_minutes.mark_rows`): the same
15-minute UTC marks, the same snapshot of the newest reading, the same blank
counts when that reading is more than 5 minutes old, the same `is_dead` and
`readings_*`. Only where the readings come from differs. Nothing is filled in: a
mark with no archive snapshot in its 15 minutes gets no rows.

The archive starts at 09:34 UTC on 2026-10-27, so 10:00 that day is the first
mark with a whole window and the first mark built.

A row already in the table is never touched, and marks from the collector's
first mark on are not built at all.
"""

import asyncio
import collections
import concurrent.futures
import contextlib
import dataclasses
import datetime
import pathlib
from typing import Any

import structlog

from velib.backfill import minute_archive
from velib.backfill.loading import bulk_save
from velib.collector.tables import fifteen_minutes
from velib.shared.database_tables import StationStatus

log = structlog.get_logger()

DATASET = "station_status_15min"
FIRST_MARK = datetime.datetime(2026, 10, 27, 10, 0, tzinfo=datetime.UTC)
_DAY = datetime.timedelta(days=1)
# A day is read this many hours of marks at a time: a whole day is 2.2
# million readings, which took about 2.5 GB of memory when read in one go.
_SLICE = datetime.timedelta(hours=3)


@dataclasses.dataclass(frozen=True)
class Batch:
    """One UTC day's rows, and the station entries the validator refused."""

    source: str
    rows: list[dict[str, Any]]
    refused: int


def build_day(root: pathlib.Path, day: datetime.date, before: datetime.datetime) -> list[Batch]:
    """The rows of every mark in the UTC day (00:00 to 23:45) from FIRST_MARK on and before `before`.

    `root` is the folder holding the archive. One batch, or none when the day has
    no rows. Raises minute_archive.ArchiveEndsEarlyError when the archive stops at or
    before the day's last mark: the day would be logged as done with its last
    marks short or missing. Reads files and uses the CPU; touches no database.
    """
    start = datetime.datetime.combine(day, datetime.time(), datetime.UTC)
    last_mark = min(start + _DAY, before) - fifteen_minutes.STEP
    rows: list[dict[str, Any]] = []
    refused = 0
    slice_first = max(start, FIRST_MARK)
    if slice_first <= last_mark:
        minute_archive.require_past(root, last_mark)
    while slice_first <= last_mark:
        slice_last = min(slice_first + _SLICE - fifteen_minutes.STEP, last_mark)
        readings, slice_refused = minute_archive.readings(
            root, slice_first - fifteen_minutes.STEP, slice_last
        )
        refused += slice_refused
        by_mark: dict[datetime.datetime, list[fifteen_minutes.Reading]] = {}
        for reading in readings:
            by_mark.setdefault(fifteen_minutes.mark_of(reading.stamp), []).append(reading)
        rows += [
            row
            for mark in sorted(by_mark)
            for row in fifteen_minutes.mark_rows(mark, by_mark[mark])
        ]
        slice_first = slice_last + fifteen_minutes.STEP
    return [Batch(minute_archive.SOURCE, rows, refused)] if rows else []


async def backfill_stations(
    root: pathlib.Path,
    first: datetime.date,
    last: datetime.date,
    *,
    before: datetime.datetime,
    session_factory: bulk_save.SessionFactory,
    bulk: bulk_save.Bulk | None = None,
    again: bool = False,
    executor: concurrent.futures.Executor | None = None,
    build_ahead: int = 4,
    pause_seconds: float = 0.0,
) -> int:
    """Load the UTC days `first` to `last` into `station_status_15min`; returns the rows added.

    `before` is the collector's first mark: no mark at or after it is built. It
    must be on a quarter hour (ValueError if not), or the mark before it would be
    built from part of its 15 minutes. A day that an earlier run logged is skipped
    unless `again` is set (for a day whose archive file has grown since); loading it
    again only adds rows that are missing. With `bulk`, a day's rows travel as one
    file that the database imports itself; without it they go in INSERT statements,
    which only suits small loads. Either way each day is one transaction with its
    log rows, so a stopped run resumes at the day it was on. A day the archive
    doesn't cover to its end stops the run with minute_archive.ArchiveEndsEarlyError;
    the days before it stay loaded. Only one bulk load of
    the table may run at a time: a second raises bulk_save.AlreadyRunningError. Days are built on `executor` (a process pool makes a long run
    faster), at most `build_ahead` of them waiting in memory, and loaded one after
    another, `pause_seconds` apart, so the collector is never starved of the database.
    """
    if fifteen_minutes.quarter_floor(before) != before:
        raise ValueError(f"{before.isoformat()} is not on a quarter hour")
    lock = bulk_save.only_run(session_factory, StationStatus) if bulk else contextlib.nullcontext()
    async with lock:
        done = set() if again else await bulk_save.logged_batches(session_factory, DATASET)
        days = [first + _DAY * offset for offset in range((last - first).days + 1)]
        days = [day for day in days if day.isoformat() not in done]
        loop = asyncio.get_running_loop()
        builds: collections.deque[asyncio.Future[list[Batch]]] = collections.deque()
        added = 0
        for position, day in enumerate(days):
            # Keep the builders busy with the next few days while this one is loaded.
            for coming in days[position + len(builds) : position + build_ahead]:
                builds.append(loop.run_in_executor(executor, build_day, root, coming, before))
            batches = await builds.popleft()
            if bulk and batches:
                await bulk_save.stage(
                    bulk, StationStatus, [row for batch in batches for row in batch.rows]
                )
            async with session_factory() as session, session.begin():
                new_per_mark = (
                    await bulk_save.merge_staged(
                        session,
                        StationStatus,
                        expected=sum(len(batch.rows) for batch in batches),
                        count_by="ts",
                    )
                    if bulk and batches
                    else None
                )
                for batch in batches:
                    if new_per_mark is None:
                        inserted = await bulk_save.insert_new(session, StationStatus, batch.rows)
                    else:
                        inserted = sum(
                            new_per_mark[mark] for mark in {row["ts"] for row in batch.rows}
                        )
                    session.add(
                        bulk_save.log_entry(
                            dataset=DATASET,
                            source=batch.source,
                            batch=day.isoformat(),
                            times=[row["ts"] for row in batch.rows],
                            rows_inserted=inserted,
                        )
                    )
                    added += inserted
                    log.info(
                        "station_day_loaded",
                        day=day.isoformat(),
                        source=batch.source,
                        rows=len(batch.rows),
                        inserted=inserted,
                        refused_entries=batch.refused,
                    )
            if not batches:
                log.info("station_day_empty", day=day.isoformat())
            await asyncio.sleep(pause_seconds)
        if bulk:
            await bulk_save.drop_stages(session_factory, [StationStatus])
    return added
