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


def feed_time(epoch_seconds: int) -> datetime.datetime:
    """A time written in the feed (epoch seconds) as a UTC datetime."""
    return datetime.datetime.fromtimestamp(epoch_seconds, datetime.UTC)


class _AnyStations(pydantic.BaseModel):
    """The `data` part of a feed file, with at least one station of any shape."""

    stations: list[object] = pydantic.Field(min_length=1)


class _FeedEnvelope(pydantic.BaseModel):
    """The least a feed answer must be before it is saved: its timestamp and some stations.

    Deliberately loose about the stations, so a parser bug can never cost a raw file.
    """

    last_updated_other: int = pydantic.Field(alias="lastUpdatedOther", strict=True)
    data: _AnyStations


class _StationListing(pydantic.BaseModel):
    """One station in `station_information.json`; unknown fields are ignored."""

    station_id: int
    station_code: str = pydantic.Field(alias="stationCode")
    name: str
    lat: float
    lon: float
    capacity: int


class _InformationData(pydantic.BaseModel):
    """The `data` part of `station_information.json`."""

    stations: list[_StationListing]


class _InformationFile(pydantic.BaseModel):
    """A whole `station_information.json` file."""

    last_updated_other: int = pydantic.Field(alias="lastUpdatedOther")
    data: _InformationData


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
    skipped and the sync still runs from the newest saved list. Database errors
    from the sync propagate.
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

    Does nothing when no list is saved yet. A list that fails validation is
    logged as `station_list_invalid` and nothing is written.
    """
    names = await store.list_names(INFORMATION_PREFIX)
    if not names:
        return
    name = names[-1]
    raw = await store.read(name)
    try:
        listing = _InformationFile.model_validate_json(gzip.decompress(raw))
    except RAW_FILE_ERRORS:
        log.exception("station_list_invalid", name=name)
        return
    listed_at = feed_time(listing.last_updated_other)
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
        for station in listing.data.stations
    }
    async with session_factory() as session, session.begin():
        await db.upsert(session, Station, list(rows.values()))
