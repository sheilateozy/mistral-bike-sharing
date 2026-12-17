"""Hourly roll-up: keep the hourly tables in step with the two 15-minute tables.

Three tables are built here, all inside the database (no row travels through
this program):

- `station_hourly`: each station's `flows_15min` and `station_status_15min` rows,
  four marks to the hour;
- `station_neighbours_hourly`: for each station, the `station_hourly` rows of the
  stations within `NEIGHBOUR_RADIUS_M`, added together;
- `network_hourly`: every station's flow counts, added together.

An hour is named by its END, like a 15-minute mark: the 14:00 hour is the marks
13:15, 13:30, 13:45 and 14:00.

The job runs every minute and reads no clock. An hour is built once BOTH
15-minute tables have a row at or past its end, so a half-arrived hour is never
taken for a quiet one. Each run rebuilds the newest hour it has, then builds every
later finished hour, so a hole (a restart, an outage, the very first run on an
empty table) closes by itself, a day per transaction.

The newest hour is rebuilt because its inputs still move: tidy rebuilds its
newest mark 15 minutes later, when a raw file can have landed late. A row is
written again only when it comes out different. A rebuild that changes nothing
still locks each row of the hour for a moment (`ON CONFLICT DO UPDATE` locks
every row it meets), which costs about 170 kB of write-ahead log a run and no
new row version. The limit: a 15-minute row that changes after a later hour was
built is not picked up.

The first fill starts at the oldest status row, so a flow row older than every
status row would never be built. Both tables start at the same mark.
"""

import datetime
from collections.abc import Mapping
from typing import Any, cast

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.orm
import structlog

from velib.collector.schedule import EPOCH
from velib.collector.tables import fifteen_minutes
from velib.shared.database_tables import (
    TIMESTAMPTZ,
    Base,
    Flow,
    NetworkHour,
    StationHour,
    StationNeighbour,
    StationNeighboursHour,
    StationStatus,
)

log = structlog.get_logger()

# A SELECT of any shape, and the two kinds of column expression the builders below mix.
type _Rows = sqlalchemy.Select[*tuple[Any, ...]]
type _Column = sqlalchemy.ColumnElement[Any] | sqlalchemy.orm.InstrumentedAttribute[Any]

HOUR = datetime.timedelta(hours=1)
# Hours built per transaction while catching up. A day is about 37,000 station rows.
BATCH = datetime.timedelta(days=1)
# How close a station must be to count as a neighbour. `station_neighbours` holds
# every pair up to 600 metres; riders turned away walk to the nearest few.
NEIGHBOUR_RADIUS_M = 300
# The key of the Postgres advisory lock a build holds. Any number no other job uses.
BUILD_LOCK = 2026_12_13


def _hour_at_or_before(moment: datetime.datetime) -> datetime.datetime:
    """The whole UTC hour at or before `moment`."""
    return EPOCH + (moment - EPOCH) // HOUR * HOUR


def _marks_by_hour(
    model: type[Base], first: datetime.datetime, last: datetime.datetime
) -> sqlalchemy.Subquery:
    """The 15-minute rows of `model` in the hours `first` to `last`, each with its `hour`.

    A mark sits on a quarter hour, and its hour is the first whole hour at or
    after it. The hours are counted
    from 1970-01-01 00:00 UTC, so they are UTC hours whatever the session's time
    zone is.
    """
    table = cast(sqlalchemy.Table, model.__table__)
    hour = (
        sqlalchemy.func.date_bin(HOUR, table.c.ts - fifteen_minutes.STEP, EPOCH, type_=TIMESTAMPTZ)
        + HOUR
    )
    return (
        sqlalchemy.select(table, hour.label("hour"))
        .where(table.c.ts > first - HOUR, table.c.ts <= last)
        .subquery()
    )


def _in_table_order(model: type[Base], columns: Mapping[str, _Column]) -> _Rows:
    """A SELECT of `columns` in the order of `model`'s table; KeyError if a column is missing."""
    return sqlalchemy.select(
        *(columns[column.name].label(column.name) for column in model.__table__.columns)
    )


def _station_hours(first: datetime.datetime, last: datetime.datetime) -> _Rows:
    """The `station_hourly` row of every station-hour from `first` to `last`.

    A station-hour comes out when it has a status row or a flow row; one table's
    side is then empty: no counts, or no readings and no snapshot.
    """
    marks = _marks_by_hour(StationStatus, first, last)
    on_the_hour = marks.c.ts == marks.c.hour
    in_service = sqlalchemy.and_(marks.c.is_installed, marks.c.is_renting, marks.c.is_returning)
    # One row sits on the hour mark at most, so max() and bool_or() just hand its value over.
    snapshot = {
        name: sqlalchemy.func.max(marks.c[name]).filter(on_the_hour).label(name)
        for name in ("bikes", "docks", "mechanical", "ebikes")
    } | {
        name: sqlalchemy.func.bool_or(marks.c[name]).filter(on_the_hour).label(name)
        for name in ("is_installed", "is_renting", "is_returning", "is_dead")
    }
    status = (
        sqlalchemy.select(
            marks.c.station_id,
            marks.c.hour,
            sqlalchemy.func.count().label("status_marks"),
            *(
                sqlalchemy.func.sum(marks.c[name]).label(name)
                for name in ("readings_got", "readings_empty", "readings_full")
            ),
            *snapshot.values(),
            sqlalchemy.func.count().filter(~in_service).label("marks_out_of_service"),
        )
        .group_by(marks.c.station_id, marks.c.hour)
        .subquery("status")
    )
    moves = _marks_by_hour(Flow, first, last)
    counts = ("pickups", "returns", "truck_in", "truck_out")
    flows = (
        sqlalchemy.select(
            moves.c.station_id,
            moves.c.hour,
            sqlalchemy.func.count().label("flow_marks"),
            *(sqlalchemy.func.sum(moves.c[name]).label(name) for name in counts),
        )
        .group_by(moves.c.station_id, moves.c.hour)
        .subquery("flows")
    )
    none_is_zero = ("status_marks", "readings_got", "readings_empty", "readings_full")
    return _in_table_order(
        StationHour,
        {
            "station_id": sqlalchemy.func.coalesce(status.c.station_id, flows.c.station_id),
            "ts": sqlalchemy.func.coalesce(status.c.hour, flows.c.hour),
            "flow_marks": sqlalchemy.func.coalesce(flows.c.flow_marks, 0),
            "marks_out_of_service": sqlalchemy.func.coalesce(status.c.marks_out_of_service, 0),
        }
        | {name: flows.c[name] for name in counts}
        | {name: sqlalchemy.func.coalesce(status.c[name], 0) for name in none_is_zero}
        | {name: status.c[name] for name in snapshot},
    ).select_from(
        status.join(
            flows,
            sqlalchemy.and_(
                status.c.station_id == flows.c.station_id, status.c.hour == flows.c.hour
            ),
            full=True,
        )
    )


def _neighbour_hours(first: datetime.datetime, last: datetime.datetime) -> _Rows:
    """The `station_neighbours_hourly` row of every station-hour from `first` to `last`.

    Read from the `station_hourly` rows of those hours, so it must run after they
    are written.
    """
    return (
        _in_table_order(
            StationNeighboursHour,
            {
                "station_id": StationNeighbour.station_id,
                "ts": StationHour.ts,
                "neighbours": sqlalchemy.func.count(),
                "readings_got": sqlalchemy.func.sum(StationHour.readings_got),
                "readings_empty": sqlalchemy.func.sum(StationHour.readings_empty),
                "readings_full": sqlalchemy.func.sum(StationHour.readings_full),
                "neighbours_out_of_service": sqlalchemy.func.count().filter(
                    StationHour.marks_out_of_service > 0
                ),
            },
        )
        .join_from(
            StationNeighbour, StationHour, StationHour.station_id == StationNeighbour.neighbour_id
        )
        .where(
            StationNeighbour.distance_m <= NEIGHBOUR_RADIUS_M, StationHour.ts.between(first, last)
        )
        .group_by(StationNeighbour.station_id, StationHour.ts)
    )


def _network_hours(first: datetime.datetime, last: datetime.datetime) -> _Rows:
    """The `network_hourly` row of every hour from `first` to `last`, read from `station_hourly`.

    Only stations with a flow row count; an hour in which no station has one gets no row.
    """
    return (
        _in_table_order(
            NetworkHour,
            {
                "ts": StationHour.ts,
                "stations": sqlalchemy.func.count(),
                "flow_marks": sqlalchemy.func.sum(StationHour.flow_marks),
                "pickups": sqlalchemy.func.sum(StationHour.pickups),
                "returns": sqlalchemy.func.sum(StationHour.returns),
                "truck_in": sqlalchemy.func.sum(StationHour.truck_in),
                "truck_out": sqlalchemy.func.sum(StationHour.truck_out),
            },
        )
        .where(StationHour.flow_marks > 0, StationHour.ts.between(first, last))
        .group_by(StationHour.ts)
    )


def _upsert(model: type[Base], rows: _Rows) -> sqlalchemy.dialects.postgresql.Insert:
    """INSERT `rows` into `model`'s table; a row already there is overwritten if it differs.

    `rows` must give the table's columns in the table's order. A row that comes
    out the same is left alone: rewriting 1,500 unchanged rows a minute would fill
    the table with dead row versions for nothing.
    """
    table = cast(sqlalchemy.Table, model.__table__)
    insert = sqlalchemy.dialects.postgresql.insert(table).from_select(
        [column.name for column in table.columns], rows
    )
    values = [column for column in table.columns if not column.primary_key]
    return insert.on_conflict_do_update(
        index_elements=list(table.primary_key.columns),
        set_={column.name: insert.excluded[column.name] for column in values},
        where=sqlalchemy.tuple_(*values).is_distinct_from(
            sqlalchemy.tuple_(*(insert.excluded[column.name] for column in values))
        ),
    )


# What one batch writes, in the order it must run: log field -> table and its rows.
_BUILDS = {
    "station_rows": (StationHour, _station_hours),
    "neighbour_rows": (StationNeighboursHour, _neighbour_hours),
    "network_rows": (NetworkHour, _network_hours),
}


async def keep_up(
    _beat: datetime.datetime, *, session_factory: fifteen_minutes.SessionFactory
) -> None:
    """The timer job: rebuild the newest hour, then build every later finished hour.

    An hour is finished when both `station_status_15min` and `flows_15min` have a
    row at or past its end. With an empty `station_hourly` the first hour is the
    one of the oldest status row. Hours are built `BATCH` at a time, each batch
    one transaction, so a run that fails or is cut off keeps the batches it
    finished and the next run carries on after them. Logs one `hours_built` line
    per batch that wrote a row; `new_hours` in it is how far the newest hour
    moved, 0 for a rebuild alone.

    Both collector copies run this job. A batch holds an advisory lock for its
    transaction, and a run that finds the lock taken stops there: the other copy
    is building the same rows. Database errors propagate.
    """
    oldest_mark = sqlalchemy.func.min(StationStatus.ts)
    async with session_factory() as session:
        newest, oldest, status_reached, flows_reached = (
            await session.execute(
                sqlalchemy.select(
                    sqlalchemy.select(sqlalchemy.func.max(StationHour.ts)).scalar_subquery(),
                    sqlalchemy.select(oldest_mark).scalar_subquery(),
                    sqlalchemy.select(sqlalchemy.func.max(StationStatus.ts)).scalar_subquery(),
                    sqlalchemy.select(sqlalchemy.func.max(Flow.ts)).scalar_subquery(),
                )
            )
        ).one()
    if status_reached is None or flows_reached is None:
        return
    last = _hour_at_or_before(min(status_reached, flows_reached))
    # The oldest mark's own hour: the first whole hour at or after it.
    first = (
        newest if newest is not None else _hour_at_or_before(oldest + HOUR - fifteen_minutes.STEP)
    )
    while first <= last:
        end = min(first + BATCH - HOUR, last)
        async with session_factory() as session, session.begin():
            if not await session.scalar(
                sqlalchemy.select(sqlalchemy.func.pg_try_advisory_xact_lock(BUILD_LOCK))
            ):
                return
            written = {
                name: cast(
                    sqlalchemy.CursorResult[Any],
                    await session.execute(
                        # Without this option SQLAlchemy doesn't keep an INSERT's row count.
                        _upsert(model, rows(first, end)),
                        execution_options={"preserve_rowcount": True},
                    ),
                ).rowcount
                for name, (model, rows) in _BUILDS.items()
            }
        if any(written.values()):
            log.info(
                "hours_built",
                first=first.isoformat(),
                last=end.isoformat(),
                new_hours=(end - newest) // HOUR
                if newest is not None
                else (end - first) // HOUR + 1,
                **written,
            )
        newest = end
        first = end + HOUR
