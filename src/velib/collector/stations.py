"""The Vélib' fetch jobs: save each raw feed answer once, and keep the station list.

A fetch can't be redone, so it does as little as possible: fetch, check just
enough to name the raw file, save it gzipped and write-once, record the outcome.
A status file is named by the timestamp inside it, because the feed's servers are
out of sync: a fetch can return an older copy than the fetch before, or the same
copy twice, and then the name is already taken and nothing new is saved.
"""

import datetime
import gzip
import zlib
from collections.abc import Callable
from typing import Annotated

import google.api_core.exceptions
import httpx2
import pydantic
import sqlalchemy.ext.asyncio
import structlog

from velib import db
from velib.collector import fetching
from velib.models import Feed, Station
from velib.storage import ObjectStore

log = structlog.get_logger()

FEED_ROOT = "https://velib-metropole-opendata.smovengo.cloud/opendata/Velib_Metropole"
STATUS_URL = f"{FEED_ROOT}/station_status.json"
INFORMATION_URL = f"{FEED_ROOT}/station_information.json"
STATUS_PREFIX = "velib/station_status/"
INFORMATION_PREFIX = "velib/station_information/"

# What a fetch job records as a failed fetch instead of raising. A storage error is
# a GoogleAPIError from the real bucket, or an OSError (TimeoutError included) on
# the way there.
_FETCH_JOB_ERRORS = (
    *fetching.FETCH_ERRORS,
    pydantic.ValidationError,
    google.api_core.exceptions.GoogleAPIError,
    OSError,
)
# What a raw file that isn't valid gzip, JSON or the expected shape raises when read.
RAW_FILE_ERRORS = (pydantic.ValidationError, gzip.BadGzipFile, EOFError, zlib.error)
_REASON_CHARS = 200

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def status_name(stamp: datetime.datetime) -> str:
    """The object name of the status file stamped `stamp`; names sort in time order (UTC)."""
    return f"{STATUS_PREFIX}{stamp.astimezone(datetime.UTC):%Y/%m/%d/%Y%m%dT%H%M%SZ}.json.gz"


def information_name(day: datetime.date) -> str:
    """The object name of the station list for one UTC day."""
    return f"{INFORMATION_PREFIX}{day:%Y%m%d}.json.gz"


# The feed types below accept only what the database columns can store, so an odd
# value is skipped at validation instead of making an upsert fail on every rerun.
# They are strict: JSON `true` or "222" is not silently read as a number.
_END_OF_9999 = 253_402_300_800
_INT32_MAX = 2**31 - 1

# Epoch seconds that `feed_time` can turn into a datetime (up to the end of year 9999).
# A feed that switched to milliseconds fails this check instead of crashing.
type FeedEpoch = Annotated[int, pydantic.Field(strict=True, ge=0, lt=_END_OF_9999)]
# A feed file's own timestamp: from 2020 on, so a broken "0" can't name a 1970 file.
type FileEpoch = Annotated[int, pydantic.Field(strict=True, ge=1_577_836_800, lt=_END_OF_9999)]
# A station id: fits the BIGINT column.
type StationId = Annotated[int, pydantic.Field(strict=True, ge=0, lt=2**63)]
# A count of bikes, docks or capacity: fits the INTEGER column, never negative.
type Count = Annotated[int, pydantic.Field(strict=True, ge=0, le=_INT32_MAX)]


def _storable(text: str) -> str:
    """`text` unchanged if Postgres can store it: no NUL character.

    Invalid UTF-8 (a lone surrogate) never gets this far: pydantic's JSON parser
    already rejects the whole file.
    """
    if "\x00" in text:
        raise ValueError("contains a NUL character")
    return text


# Text that fits a VARCHAR column.
type Text = Annotated[str, pydantic.Field(strict=True), pydantic.AfterValidator(_storable)]


def int32_total(value: int) -> int:
    """`value` unchanged if it fits an INTEGER column; for sums of `Count`s."""
    if value > _INT32_MAX:
        raise ValueError(f"{value} does not fit a 32-bit integer")
    return value


def feed_time(epoch_seconds: int) -> datetime.datetime:
    """A time written in the feed (epoch seconds, a valid `FeedEpoch`) as a UTC datetime."""
    return datetime.datetime.fromtimestamp(epoch_seconds, datetime.UTC)


class _AnyStations(pydantic.BaseModel):
    """The `data` part of a feed file, with at least one station of any shape."""

    stations: list[object] = pydantic.Field(min_length=1)


class _FeedEnvelope(pydantic.BaseModel):
    """The least a feed answer must be before it is saved: its timestamp and some stations.

    Deliberately loose about the stations, so a parser bug can never cost a raw file.
    """

    last_updated_other: FileEpoch = pydantic.Field(alias="lastUpdatedOther")
    data: _AnyStations


class _RawStations(pydantic.BaseModel):
    """The `data` part of a saved feed file, each station still unchecked."""

    stations: list[object]


class RawFeedFile(pydantic.BaseModel):
    """A saved feed file, checked only as a whole; check each station with `validate_each`.

    So one odd station entry costs that station's reading, not the whole file.
    """

    last_updated_other: FileEpoch = pydantic.Field(alias="lastUpdatedOther")
    data: _RawStations


def validate_each[Model: pydantic.BaseModel](
    model: type[Model], entries: list[object]
) -> tuple[list[Model], int]:
    """The entries that fit `model`, validated, and how many were skipped because they don't."""
    valid: list[Model] = []
    skipped = 0
    for entry in entries:
        try:
            valid.append(model.model_validate(entry))
        except pydantic.ValidationError:
            skipped += 1
    return valid, skipped


class _StationListing(pydantic.BaseModel):
    """One station in `station_information.json`, as the `stations` table can store it.

    Unknown fields are ignored.
    """

    station_id: StationId
    station_code: Text = pydantic.Field(alias="stationCode")
    name: Text
    lat: float = pydantic.Field(strict=True, ge=-90, le=90, allow_inf_nan=False)
    lon: float = pydantic.Field(strict=True, ge=-180, le=180, allow_inf_nan=False)
    capacity: Count


def _reason(error: Exception) -> str:
    """`ErrorType: first line of the message`, kept short for the log and `fetch_log`."""
    lines = str(error).splitlines()
    reason = f"{type(error).__name__}: {lines[0]}" if lines else type(error).__name__
    return reason[:_REASON_CHARS]


async def _fetch_and_save(
    feed: Feed,
    url: str,
    beat: datetime.datetime,
    name_for: Callable[[datetime.datetime], str],
    *,
    client: httpx2.AsyncClient,
    store: ObjectStore,
    run_log: fetching.RunLog,
) -> None:
    """Fetch `url`, save the body gzipped under `name_for(file timestamp)`, record the outcome.

    The saved bytes are the body exactly as received. An expected failure is
    recorded and never raised: the next beat is another chance.
    """
    try:
        body = await fetching.get(client, url)
        stamp = feed_time(_FeedEnvelope.model_validate_json(body).last_updated_other)
        saved = await store.create(name_for(stamp), gzip.compress(body, mtime=0))
    except _FETCH_JOB_ERRORS as error:
        await run_log.failed(feed, beat, _reason(error))
        return
    await run_log.succeeded(feed, beat, saved=saved, data_timestamp=stamp)


async def fetch_status(
    beat: datetime.datetime,
    *,
    client: httpx2.AsyncClient,
    store: ObjectStore,
    run_log: fetching.RunLog,
) -> None:
    """The every-minute job: save the station status answer under its own timestamp."""
    await _fetch_and_save(
        Feed.STATION_STATUS,
        STATUS_URL,
        beat,
        status_name,
        client=client,
        store=store,
        run_log=run_log,
    )


async def fetch_information(
    beat: datetime.datetime,
    *,
    client: httpx2.AsyncClient,
    store: ObjectStore,
    run_log: fetching.RunLog,
    session_factory: SessionFactory,
) -> None:
    """Save the station list once per UTC day (whichever copy is first), then sync the table.

    Safe to run again on the same day, as it is at start-up: the save is then
    skipped and the sync still runs from the newest saved list. The sync runs
    after a failed fetch too. Store and database errors from the sync propagate;
    the fetch outcome is already recorded by then.
    """
    await _fetch_and_save(
        Feed.STATION_INFORMATION,
        INFORMATION_URL,
        beat,
        lambda _stamp: information_name(beat.date()),
        client=client,
        store=store,
        run_log=run_log,
    )
    await sync_stations(store=store, session_factory=session_factory)


async def sync_stations(*, store: ObjectStore, session_factory: SessionFactory) -> None:
    """Upsert every station of the newest saved station list into `stations`, in one transaction.

    Does nothing when no list is saved yet. A file that isn't valid gzip, JSON
    or feed shape is logged as `station_list_invalid` and nothing is written.
    Station entries that don't fit are skipped (one `station_entry_invalid`
    warning with the count), so one odd entry never freezes the whole table.
    """
    names = await store.list_names(INFORMATION_PREFIX)
    if not names:
        return
    name = names[-1]
    raw = await store.read(name)
    try:
        listing = RawFeedFile.model_validate_json(gzip.decompress(raw))
    except RAW_FILE_ERRORS:
        log.exception("station_list_invalid", name=name)
        return
    listed_at = feed_time(listing.last_updated_other)
    entries, skipped = validate_each(_StationListing, listing.data.stations)
    if skipped:
        log.warning("station_entry_invalid", name=name, skipped=skipped)
    # Keyed by id: Postgres refuses an upsert that names the same row twice.
    rows = {
        station.station_id: {
            "station_id": station.station_id,
            "station_code": station.station_code,
            "name": station.name,
            "latitude": station.lat,
            "longitude": station.lon,
            "capacity": station.capacity,
            "listed_at": listed_at,
        }
        for station in entries
    }
    async with session_factory() as session, session.begin():
        await db.upsert(session, Station, list(rows.values()))
