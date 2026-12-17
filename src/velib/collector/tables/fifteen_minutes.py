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

from velib.collector.feeds.stations import (
    RAW_FILE_ERRORS,
    STATUS_PREFIX,
    Count,
    FeedEpoch,
    RawFeedFile,
    StationId,
    feed_time,
    int32_total,
    status_name,
    validate_each,
)
from velib.collector.schedule import EPOCH
from velib.shared import database
from velib.shared.database_tables import StationStatus
from velib.shared.raw_files import ObjectStore

log = structlog.get_logger()

STEP = datetime.timedelta(minutes=15)
FRESH = datetime.timedelta(minutes=5)  # a snapshot older than this before the mark is left blank
DEAD_AFTER = datetime.timedelta(hours=24)
_ONE_SECOND = datetime.timedelta(seconds=1)  # raw file names have whole seconds

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


class StationReading(pydantic.BaseModel):
    """One station in a raw `station_status.json` file; unknown fields are ignored."""

    station_id: StationId
    num_bikes_available: Count
    num_docks_available: Count
    # A list of one-key dicts, e.g. [{"mechanical": 7}, {"ebike": 2}].
    num_bikes_available_types: list[dict[str, Count]]
    is_installed: bool
    is_renting: bool
    is_returning: bool
    # Epoch seconds; 0 or missing means the station never said.
    last_reported: FeedEpoch | None = None

    @pydantic.field_validator("num_bikes_available_types")
    @classmethod
    def _totals_fit(cls, types: list[dict[str, int]]) -> list[dict[str, int]]:
        """Reject a list whose total for a bike type wouldn't fit its INTEGER column."""
        for bike_type in ("mechanical", "ebike"):
            int32_total(sum(entry.get(bike_type, 0) for entry in types))
        return types

    def bikes_of_type(self, bike_type: str) -> int:
        """How many bikes of `bike_type` are available; a type not listed is 0."""
        return sum(entry.get(bike_type, 0) for entry in self.num_bikes_available_types)


@dataclasses.dataclass(frozen=True)
class Reading:
    """One valid raw status file: when it was stamped, and each station in it by id."""

    stamp: datetime.datetime
    stations: dict[int, StationReading]


def quarter_floor(moment: datetime.datetime) -> datetime.datetime:
    """The quarter hour at or before `moment`."""
    return EPOCH + (moment - EPOCH) // STEP * STEP


def mark_of(stamp: datetime.datetime) -> datetime.datetime:
    """The mark a reading stamped `stamp` belongs to: the first quarter hour at or after it."""
    floor = quarter_floor(stamp)
    return floor if floor == stamp else floor + STEP


def stamp_of(name: str) -> datetime.datetime | None:
    """The timestamp in a raw status file's name (the inverse of `status_name`).

    None, with a `status_name_unreadable` warning, for an object under the status
    prefix that isn't named like a raw status file.
    """
    stem = name.removesuffix(".json.gz").rsplit("/", 1)[-1]
    try:
        return datetime.datetime.strptime(stem, "%Y%m%dT%H%M%S%z")
    except ValueError:
        log.warning("status_name_unreadable", name=name)
        return None


async def read_reading(store: ObjectStore, name: str) -> Reading | None:
    """The raw status file `name`, or None (logged) if its name or content isn't readable.

    A file that isn't valid gzip, JSON or feed shape is skipped as
    `status_file_invalid`. Station entries that don't fit are skipped one by one,
    with one `status_entry_invalid` warning per file. Store errors propagate.
    """
    stamp = stamp_of(name)
    if stamp is None:
        return None
    raw = await store.read(name)
    try:
        parsed = RawFeedFile.model_validate_json(gzip.decompress(raw))
    except RAW_FILE_ERRORS:
        log.exception("status_file_invalid", name=name)
        return None
    entries, skipped = validate_each(StationReading, parsed.data.stations)
    if skipped:
        log.warning("status_entry_invalid", name=name, skipped=skipped)
    # A station listed twice in one file is one reading: the later entry wins.
    return Reading(stamp=stamp, stations={entry.station_id: entry for entry in entries})


def _row(
    mark: datetime.datetime,
    station_id: int,
    readings: list[tuple[datetime.datetime, StationReading]],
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


def mark_rows(mark: datetime.datetime, readings: Iterable[Reading]) -> list[dict[str, object]]:
    """One row per station that appears in at least one of `readings`, by station id.

    The fixed order makes both collector copies lock rows in the same order.
    """
    by_station: dict[int, list[tuple[datetime.datetime, StationReading]]] = {}
    for reading in sorted(readings, key=lambda reading: reading.stamp):
        for station_id, station in reading.stations.items():
            by_station.setdefault(station_id, []).append((reading.stamp, station))
    return [_row(mark, station_id, found) for station_id, found in sorted(by_station.items())]


async def build_mark(
    mark: datetime.datetime, *, store: ObjectStore, session_factory: SessionFactory
) -> int:
    """Build (or rebuild) the rows of one 15-minute mark from the raw files; returns the row count.

    Raises ValueError if `mark` isn't on a quarter hour. Invalid raw files are
    logged and skipped. All rows are upserted in one transaction. Store and
    database errors propagate.
    """
    if quarter_floor(mark) != mark:
        raise ValueError(f"{mark.isoformat()} is not on a quarter hour")
    names = await store.list_names(
        STATUS_PREFIX,
        start=status_name(mark - STEP + _ONE_SECOND),
        end=status_name(mark + _ONE_SECOND),
    )
    readings = [reading for name in names if (reading := await read_reading(store, name))]
    rows = mark_rows(mark, readings)
    if rows:
        async with session_factory() as session, session.begin():
            await database.upsert(session, StationStatus, rows)
    log.info("mark_built", mark=mark.isoformat(), rows=len(rows), readings=len(readings))
    return len(rows)


async def tidy(
    beat: datetime.datetime, *, store: ObjectStore, session_factory: SessionFactory
) -> None:
    """The timer job: rebuild the newest mark in the table, then build every later closed mark.

    The newest mark is rebuilt because a raw file can land after tidy listed its
    window: the fetch on the same beat may save a copy stamped at or before the
    mark, and the two collector copies race. The limit: a file that arrives more
    than one tidy period (15 minutes) late is not picked up; run `build_mark` for
    its mark by hand. With an empty table it starts at the mark of the oldest raw
    file, so after a restart or a database outage the missing marks are rebuilt
    from the bucket. `beat` can be any instant (it is the current time at
    start-up). Store and database errors propagate; the next run picks up where
    this one stopped. During a long fetch outage each run re-lists every mark
    since the newest row (one list call per mark) until new rows arrive.
    """
    async with session_factory() as session:
        mark = await session.scalar(sqlalchemy.select(sqlalchemy.func.max(StationStatus.ts)))
    if mark is None:
        names = await store.list_names(STATUS_PREFIX)
        stamps = (stamp for name in names if (stamp := stamp_of(name)) is not None)
        oldest = next(stamps, None)
        if oldest is None:
            return
        mark = mark_of(oldest)
    latest = quarter_floor(beat)
    while mark <= latest:
        await build_mark(mark, store=store, session_factory=session_factory)
        mark += STEP
