"""Live flows: keep `flows_15min` growing from the raw minute status files.

The rows come from `velib.collector.tables.rider_flows.flow_rows`, the same function the history load
called, so a live row and a history row mean the same thing.

A mark's rows are built once, when they can no longer change. The van rule looks
5 minutes past the mark (`rider_flows.CONTEXT_AFTER`): a fall of 6 bikes at 13:59 is
riders, unless 6 more go at 14:01. So the 14:00 mark is built from 14:07 on, and
the job's own beat is 7 minutes after each quarter hour.

Each run starts at the mark after the newest one in the table and builds every
later mark that is ready, so a hole (a restart, a database outage, the first run
after the history load) closes by itself. It never rewrites the newest row or any
row before it, which keeps loaded history exactly as it was loaded.

This job is separate from tidy on purpose: it has its own beat, its own run
limit and its own transactions, so a failure here can't hold back the
`station_status_15min` rows or a fetch.
"""

import datetime

import sqlalchemy
import structlog

from velib.collector.feeds.stations import STATUS_PREFIX, status_name
from velib.collector.tables import fifteen_minutes, rider_flows
from velib.shared import database
from velib.shared.database_tables import Flow
from velib.shared.raw_files import ObjectStore

log = structlog.get_logger()

# A raw file is named after the feed's own timestamp, not the time it was fetched,
# and the feed can hand out a snapshot up to a minute after that timestamp. So a
# file can land up to a minute late, plus the fetch itself (under a minute). Two
# minutes past the end of the minutes the van rule needs, those files have landed.
# Measured on 13 Dec 2026: 243 files landed 0 to 61 seconds after their timestamp.
LANDING_TIME = datetime.timedelta(minutes=2)
SETTLED_AFTER = rider_flows.CONTEXT_AFTER + LANDING_TIME
_ONE_SECOND = datetime.timedelta(seconds=1)  # raw file names have whole seconds
# What the table's columns can hold: INTEGER for the four counts, SMALLINT for `steps`.
_INT32_MAX = 2**31 - 1
_INT16_MAX = 2**15 - 1
_COUNTS = ("pickups", "returns", "truck_in", "truck_out")


def _storable(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """The rows the table can hold; a row with a number too big for its column is dropped.

    The feed may send any bike count up to the INTEGER limit, so two absurd swings
    at one station add up to more than a column holds. Storing that row would fail
    the whole mark on every run, and no later mark would ever be built. Each
    dropped row is logged as `flow_row_unstorable`.
    """
    kept = []
    for row in rows:
        counts = [value for column in _COUNTS if isinstance(value := row[column], int)]
        steps = row["steps"]
        if max(counts) > _INT32_MAX or not isinstance(steps, int) or steps > _INT16_MAX:
            log.warning("flow_row_unstorable", station_id=row["station_id"], mark=str(row["ts"]))
        else:
            kept.append(row)
    return kept


async def _readings(
    mark: datetime.datetime, *, store: ObjectStore, seen: dict[str, fifteen_minutes.Reading | None]
) -> list[fifteen_minutes.Reading]:
    """Every readable raw file `flow_rows` needs for `mark`, oldest first.

    `seen` holds the files earlier marks of this run already read, by name;
    consecutive marks share 10 minutes of files. Files older than this mark needs
    are dropped from it.
    """
    start = status_name(mark - rider_flows.WINDOW - rider_flows.CONTEXT_BEFORE + _ONE_SECOND)
    names = await store.list_names(
        STATUS_PREFIX, start=start, end=status_name(mark + rider_flows.CONTEXT_AFTER + _ONE_SECOND)
    )
    for name in [name for name in seen if name < start]:
        del seen[name]
    for name in names:
        if name not in seen:
            seen[name] = await fifteen_minutes.read_reading(store, name)
    return [reading for name in names if (reading := seen[name]) is not None]


async def keep_up(
    beat: datetime.datetime, *, store: ObjectStore, session_factory: fifteen_minutes.SessionFactory
) -> None:
    """The timer job: build the flow rows of every mark after the newest one in the table.

    A mark is ready `SETTLED_AFTER` (7 minutes) after it. With an empty table the
    first mark is the one of the oldest raw file. `beat` can be any instant (it is
    the current time at start-up). Each mark is one transaction, so a run that
    fails or is cut off keeps the marks it finished and the next run carries on
    after them. A mark with no pair of readings gets no rows and is looked at
    again on every run until a later mark has rows. Invalid raw files are logged
    and skipped, and so is a row with a number too big for its column. Store and
    database errors propagate.

    The limit: a raw file that lands after its mark was built is not picked up,
    because a built mark is never rebuilt.
    """
    async with session_factory() as session:
        newest = await session.scalar(sqlalchemy.select(sqlalchemy.func.max(Flow.ts)))
    if newest is None:
        names = await store.list_names(STATUS_PREFIX)
        stamps = (stamp for name in names if (stamp := fifteen_minutes.stamp_of(name)) is not None)
        oldest = next(stamps, None)
        if oldest is None:
            return
        mark = fifteen_minutes.mark_of(oldest)
    else:
        mark = newest + rider_flows.WINDOW
    latest = fifteen_minutes.quarter_floor(beat - SETTLED_AFTER)
    seen: dict[str, fifteen_minutes.Reading | None] = {}
    while mark <= latest:
        readings = await _readings(mark, store=store, seen=seen)
        rows = _storable(rider_flows.flow_rows(readings, mark, mark))
        if rows:
            async with session_factory() as session, session.begin():
                await database.upsert(session, Flow, rows)
        log.info("flows_built", mark=mark.isoformat(), rows=len(rows), readings=len(readings))
        mark += rider_flows.WINDOW
