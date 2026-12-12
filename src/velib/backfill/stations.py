"""Backfill `station_status_15min` from the two public archives, one UTC day at a time.

The rows are built by the collector's own tidy rule (`tidy._rows`): the same
15-minute UTC marks, the same snapshot of the newest reading, the same blank
counts when that reading is more than 5 minutes old, the same `is_dead` and
`readings_*`. Only where the readings come from differs. Nothing is filled in: a
mark with no archive snapshot in its 15 minutes gets no rows.

Which archive fills which marks:

- marks before 2026-10-27 10:00 UTC: the GitHub archive (a reading every 5
  minutes at best, so `readings_got` is 1 to 5 where the collector has about 15);
- marks from then on: the Hugging Face archive (about one reading a minute). It
  starts at 09:34 UTC that day, so 10:00 is its first mark with a whole window.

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

from velib.backfill import archives, load
from velib.collector import tidy
from velib.models import StationStatus

log = structlog.get_logger()

DATASET = "station_status_15min"
FIRST_HUGGING_FACE_MARK = datetime.datetime(2026, 10, 27, 10, 0, tzinfo=datetime.UTC)
_DAY = datetime.timedelta(days=1)
# A day is read this many hours of marks at a time: a whole Hugging Face day is 2.2
# million readings, which took about 2.5 GB of memory when read in one go.
_SLICE = datetime.timedelta(hours=3)


@dataclasses.dataclass(frozen=True)
class Batch:
    """One UTC day's rows from one archive, and the station entries the validator refused."""

    source: archives.Archive
    rows: list[dict[str, Any]]
    refused: int


def _segments(
    day: datetime.date, before: datetime.datetime
) -> list[tuple[archives.Archive, datetime.datetime, datetime.datetime]]:
    """Each archive's first and last mark within the UTC day, keeping only marks before `before`."""
    first = datetime.datetime.combine(day, datetime.time(), datetime.UTC)
    last = min(first + _DAY, before) - tidy.STEP
    switch = FIRST_HUGGING_FACE_MARK
    segments = [
        (archives.Archive.GITHUB, first, min(last, switch - tidy.STEP)),
        (archives.Archive.HUGGING_FACE, max(first, switch), last),
    ]
    return [segment for segment in segments if segment[1] <= segment[2]]


def build_day(root: pathlib.Path, day: datetime.date, before: datetime.datetime) -> list[Batch]:
    """The rows of every mark in the UTC day (00:00 to 23:45) that is before `before`.

    `root` is the folder holding both archives. One batch per archive that has
    rows for the day. Reads files and uses the CPU; touches no database.
    """
    batches = []
    for source, first_mark, last_mark in _segments(day, before):
        rows: list[dict[str, Any]] = []
        refused = 0
        slice_first = first_mark
        while slice_first <= last_mark:
            slice_last = min(slice_first + _SLICE - tidy.STEP, last_mark)
            readings, slice_refused = archives.readings(
                source, root, slice_first - tidy.STEP, slice_last
            )
            refused += slice_refused
            by_mark: dict[datetime.datetime, list[tidy._Reading]] = {}
            for reading in readings:
                by_mark.setdefault(tidy._mark_of(reading.stamp), []).append(reading)
            rows += [row for mark in sorted(by_mark) for row in tidy._rows(mark, by_mark[mark])]
            slice_first = slice_last + tidy.STEP
        if rows:
            batches.append(Batch(source, rows, refused))
    return batches


async def backfill_stations(
    root: pathlib.Path,
    first: datetime.date,
    last: datetime.date,
    *,
    before: datetime.datetime,
    session_factory: load.SessionFactory,
    bulk: load.Bulk | None = None,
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
    log rows, so a stopped run resumes at the day it was on. Only one bulk load of
    the table may run at a time: a second raises load.AlreadyRunningError. Days are built on `executor` (a process pool makes a long run
    faster), at most `build_ahead` of them waiting in memory, and loaded one after
    another, `pause_seconds` apart, so the collector is never starved of the database.
    """
    if tidy._floor(before) != before:
        raise ValueError(f"{before.isoformat()} is not on a quarter hour")
    lock = load.only_run(session_factory, StationStatus) if bulk else contextlib.nullcontext()
    async with lock:
        done = set() if again else await load.logged_batches(session_factory, DATASET)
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
                await load.stage(
                    bulk, StationStatus, [row for batch in batches for row in batch.rows]
                )
            async with session_factory() as session, session.begin():
                new_per_mark = (
                    await load.merge_staged(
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
                        inserted = await load.insert_new(session, StationStatus, batch.rows)
                    else:
                        # The day's two archives never share a mark, so marks tell them apart.
                        inserted = sum(
                            new_per_mark[mark] for mark in {row["ts"] for row in batch.rows}
                        )
                    session.add(
                        load.log_entry(
                            dataset=DATASET,
                            source=batch.source.value,
                            batch=day.isoformat(),
                            times=[row["ts"] for row in batch.rows],
                            rows_inserted=inserted,
                        )
                    )
                    added += inserted
                    log.info(
                        "station_day_loaded",
                        day=day.isoformat(),
                        source=batch.source.value,
                        rows=len(batch.rows),
                        inserted=inserted,
                        refused_entries=batch.refused,
                    )
            if not batches:
                log.info("station_day_empty", day=day.isoformat())
            await asyncio.sleep(pause_seconds)
        if bulk:
            await load.drop_stages(session_factory, [StationStatus])
    return added
