"""Tidy: turn the raw minute status files into one row per station per 15-minute mark.

A mark (14:00:00Z, 14:15:00Z, ...) is built from the raw files stamped in the 15
minutes up to it: after `mark - 15 min`, up to and including the mark. The bike
and dock counts are a snapshot of the newest of those readings, never an average,
and are left blank when that reading is more than 5 minutes older than the mark.
Nothing is ever filled in: a mark with no readings gets no rows.

Every row comes from the raw files alone and is written with an upsert, so a
mark can be rebuilt any time and gives the same rows.
"""

import dataclasses
import datetime
import gzip
from collections.abc import Iterable

import pydantic
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib import db
from velib.collector.schedule import EPOCH
from velib.collector.stations import RAW_FILE_ERRORS, STATUS_PREFIX, feed_time, status_name
from velib.models import StationStatus
from velib.storage import ObjectStore

log = structlog.get_logger()

STEP = datetime.timedelta(minutes=15)
FRESH = datetime.timedelta(minutes=5)  # a snapshot older than this before the mark is left blank
DEAD_AFTER = datetime.timedelta(hours=24)
_ONE_SECOND = datetime.timedelta(seconds=1)  # raw file names have whole seconds

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


class _StationReading(pydantic.BaseModel):
    """One station in a raw `station_status.json` file; unknown fields are ignored."""

    station_id: int
    num_bikes_available: int
    num_docks_available: int
    # A list of one-key dicts, e.g. [{"mechanical": 7}, {"ebike": 2}].
    num_bikes_available_types: list[dict[str, int]]
    is_installed: bool
    is_renting: bool
    is_returning: bool
    # Epoch seconds; 0 or missing means the station never said.
    last_reported: int | None = None

    def bikes_of_type(self, bike_type: str) -> int:
        """How many bikes of `bike_type` are available; a type not listed is 0."""
        return sum(entry.get(bike_type, 0) for entry in self.num_bikes_available_types)


class _StatusData(pydantic.BaseModel):
    """The `data` part of a raw status file."""

    stations: list[_StationReading]


class _StatusFile(pydantic.BaseModel):
    """A whole raw `station_status.json` file."""

    data: _StatusData


@dataclasses.dataclass(frozen=True)
class _Reading:
    """One valid raw status file: when it was stamped, and each station in it by id."""

    stamp: datetime.datetime
    stations: dict[int, _StationReading]


def _floor(moment: datetime.datetime) -> datetime.datetime:
    """The quarter hour at or before `moment`."""
    return EPOCH + (moment - EPOCH) // STEP * STEP


def _mark_of(stamp: datetime.datetime) -> datetime.datetime:
    """The mark a reading stamped `stamp` belongs to: the first quarter hour at or after it."""
    floor = _floor(stamp)
    return floor if floor == stamp else floor + STEP


def _stamp_of(name: str) -> datetime.datetime:
    """The timestamp in a raw status file's name, the inverse of `status_name`."""
    stem = name.removesuffix(".json.gz").rsplit("/", 1)[-1]
    return datetime.datetime.strptime(stem, "%Y%m%dT%H%M%S%z")


async def _read_reading(store: ObjectStore, name: str) -> _Reading | None:
    """The raw status file `name`, or None (logged) if it isn't valid gzip, JSON or shape.

    Errors reading from the store propagate.
    """
    raw = await store.read(name)
    try:
        parsed = _StatusFile.model_validate_json(gzip.decompress(raw))
    except RAW_FILE_ERRORS:
        log.exception("status_file_invalid", name=name)
        return None
    return _Reading(
        stamp=_stamp_of(name),
        stations={station.station_id: station for station in parsed.data.stations},
    )


def _row(
    mark: datetime.datetime,
    station_id: int,
    readings: list[tuple[datetime.datetime, _StationReading]],
) -> dict[str, object]:
    """The `station_status_15min` row for one station, from its readings in the window, oldest first."""
    reading_at, newest = readings[-1]
    fresh = mark - reading_at <= FRESH
    last_reported = feed_time(newest.last_reported) if newest.last_reported else None
    return {
        "station_id": station_id,
        "ts": mark,
        "reading_at": reading_at,
        "bikes": newest.num_bikes_available if fresh else None,
        "docks": newest.num_docks_available if fresh else None,
        "mechanical": newest.bikes_of_type("mechanical") if fresh else None,
        "ebikes": newest.bikes_of_type("ebike") if fresh else None,
        "is_installed": newest.is_installed,
        "is_renting": newest.is_renting,
        "is_returning": newest.is_returning,
        "last_reported": last_reported,
        "is_dead": last_reported is None or mark - last_reported > DEAD_AFTER,
        "readings_got": len(readings),
        "readings_empty": sum(station.num_bikes_available == 0 for _, station in readings),
        "readings_full": sum(station.num_docks_available == 0 for _, station in readings),
    }


def _rows(mark: datetime.datetime, readings: Iterable[_Reading]) -> list[dict[str, object]]:
    """One row per station that appears in at least one of `readings`."""
    by_station: dict[int, list[tuple[datetime.datetime, _StationReading]]] = {}
    for reading in sorted(readings, key=lambda reading: reading.stamp):
        for station_id, station in reading.stations.items():
            by_station.setdefault(station_id, []).append((reading.stamp, station))
    return [_row(mark, station_id, found) for station_id, found in by_station.items()]


async def build_mark(
    mark: datetime.datetime, *, store: ObjectStore, session_factory: SessionFactory
) -> int:
    """Build (or rebuild) the rows of one 15-minute mark from the raw files; returns the row count.

    Raises ValueError if `mark` isn't on a quarter hour. Invalid raw files are
    logged and skipped. All rows are upserted in one transaction. Store and
    database errors propagate.
    """
    if _floor(mark) != mark:
        raise ValueError(f"{mark.isoformat()} is not on a quarter hour")
    names = await store.list_names(
        STATUS_PREFIX,
        start=status_name(mark - STEP + _ONE_SECOND),
        end=status_name(mark + _ONE_SECOND),
    )
    readings = [reading for name in names if (reading := await _read_reading(store, name))]
    rows = _rows(mark, readings)
    if rows:
        async with session_factory() as session, session.begin():
            await db.upsert(session, StationStatus, rows)
    log.info("mark_built", mark=mark.isoformat(), rows=len(rows), readings=len(readings))
    return len(rows)


async def tidy(
    beat: datetime.datetime, *, store: ObjectStore, session_factory: SessionFactory
) -> None:
    """The timer job: build every mark after the newest one in the table, up to the latest closed one.

    With an empty table it starts at the mark of the oldest raw file, so after a
    restart or a database outage the missing marks are rebuilt from the bucket.
    `beat` can be any instant (it is the current time at start-up). Store and
    database errors propagate; the next run picks up where this one stopped.
    """
    async with session_factory() as session:
        newest = await session.scalar(sqlalchemy.select(sqlalchemy.func.max(StationStatus.ts)))
    if newest is not None:
        mark = newest + STEP
    else:
        names = await store.list_names(STATUS_PREFIX)
        if not names:
            return
        mark = _mark_of(_stamp_of(names[0]))
    latest = _floor(beat)
    while mark <= latest:
        await build_mark(mark, store=store, session_factory=session_factory)
        mark += STEP
