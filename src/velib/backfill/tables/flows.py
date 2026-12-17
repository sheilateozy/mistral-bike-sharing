"""Backfill `flows_15min` from the public minute archive, one UTC day at a time.

The rows are built by `velib.collector.tables.flows.flow_rows`, the same function a live job
would call. The archive has a reading about every minute, and starts on
27 October 2026.
"""

import asyncio
import collections
import concurrent.futures
import contextlib
import datetime
import pathlib
from typing import Any

import structlog

from velib.backfill import archives
from velib.backfill.loading import load
from velib.backfill.tables.stations import FIRST_MARK
from velib.collector.tables import flows, tidy
from velib.shared.models import Flow

log = structlog.get_logger()

DATASET = "flows_15min"
_DAY = datetime.timedelta(days=1)
# Marks read at a time, to keep a day's 2.2 million readings out of memory at once.
_SLICE = datetime.timedelta(hours=3)


def build_day(
    root: pathlib.Path, day: datetime.date, before: datetime.datetime
) -> list[dict[str, Any]]:
    """The flow rows of every mark in the UTC day (00:00 to 23:45) that is before `before`.

    Marks before the minute archive's first whole window get none. Raises
    archives.ArchiveEndsEarlyError when the archive stops at or before the last minute the
    day's last mark needs (the 5 minutes after it included): a van visit cut off
    there would be stored as riders. Reads files and uses the CPU; touches no
    database.
    """
    start = datetime.datetime.combine(day, datetime.time(), datetime.UTC)
    first = max(start, FIRST_MARK)
    last = min(start + _DAY, before) - tidy.STEP
    rows: list[dict[str, Any]] = []
    if first <= last:
        archives.require_past(root, last + flows.CONTEXT_AFTER)
    while first <= last:
        slice_last = min(first + _SLICE - tidy.STEP, last)
        readings, _ = archives.readings(
            root,
            first - flows.WINDOW - flows.CONTEXT_BEFORE,
            slice_last + flows.CONTEXT_AFTER,
        )
        rows += flows.flow_rows(readings, first, slice_last)
        first = slice_last + tidy.STEP
    return rows


async def backfill_flows(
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
) -> int:
    """Load the UTC days `first` to `last` into `flows_15min`; returns the rows added.

    `before` is the first mark a live job covers: no mark at or after it is built.
    A day an earlier run logged is skipped unless `again` is set. A row already in
    the table is never changed. With `bulk`, a day's rows travel as one file that
    the database imports itself. Each day is one transaction with its log row. A
    day the archive doesn't cover to its end stops the run with
    archives.ArchiveEndsEarlyError; the days before it stay loaded. Only
    one bulk load of the table may run at a time: a second raises
    load.AlreadyRunningError.
    """
    if tidy._floor(before) != before:
        raise ValueError(f"{before.isoformat()} is not on a quarter hour")
    lock = load.only_run(session_factory, Flow) if bulk else contextlib.nullcontext()
    async with lock:
        done = set() if again else await load.logged_batches(session_factory, DATASET)
        days = [first + _DAY * offset for offset in range((last - first).days + 1)]
        days = [day for day in days if day.isoformat() not in done]
        loop = asyncio.get_running_loop()
        builds: collections.deque[asyncio.Future[list[dict[str, Any]]]] = collections.deque()
        added = 0
        for position, day in enumerate(days):
            for coming in days[position + len(builds) : position + build_ahead]:
                builds.append(loop.run_in_executor(executor, build_day, root, coming, before))
            rows = await builds.popleft()
            if not rows:
                log.info("flow_day_empty", day=day.isoformat())
                continue
            if bulk:
                await load.stage(bulk, Flow, rows)
            async with session_factory() as session, session.begin():
                if bulk:
                    new = await load.merge_staged(session, Flow, expected=len(rows), count_by="ts")
                    inserted = sum(new.values())
                else:
                    inserted = await load.insert_new(session, Flow, rows)
                session.add(
                    load.log_entry(
                        dataset=DATASET,
                        source=archives.SOURCE,
                        batch=day.isoformat(),
                        times=[row["ts"] for row in rows],
                        rows_inserted=inserted,
                    )
                )
            added += inserted
            log.info("flow_day_loaded", day=day.isoformat(), rows=len(rows), inserted=inserted)
        if bulk:
            await load.drop_stages(session_factory, [Flow])
    return added
