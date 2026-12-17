"""The Vélib' fetch jobs: save each raw answer once, record the outcome, keep the station list."""

import datetime
import gzip
import json

import google.api_core.exceptions
import google.auth.exceptions
import httpx2
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.support.fakes import FakeClock, MemoryObjectStore
from tests.support.feeds import feed_body, information_entry, status_entry
from velib.collector import fetching
from velib.collector.feeds import stations
from velib.shared.database_tables import Feed, FetchLog, Station

BEAT = datetime.datetime(2026, 12, 12, 9, 15, tzinfo=datetime.UTC)
STAMP = datetime.datetime(2026, 12, 12, 9, 14, 47, tzinfo=datetime.UTC)
NEXT_DAY_BEAT = BEAT + datetime.timedelta(days=1)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def status_body(stamp: datetime.datetime) -> bytes:
    """A status file with two stations, stamped `stamp`."""
    return feed_body(
        stamp,
        [
            status_entry(213688169, mechanical=7, ebikes=2, docks=26, last_reported=stamp),
            status_entry(4294967301, mechanical=0, ebikes=0, docks=20, last_reported=stamp),
        ],
    )


def information_body(stamp: datetime.datetime, *, capacity: int) -> bytes:
    """A station list with two stations; the first one's capacity is `capacity`."""
    return feed_body(
        stamp,
        [
            information_entry(213688169, name="Benjamin Godard - Victor Hugo", capacity=capacity),
            information_entry(4294967301, name="Place de la Nation", capacity=20, lat=48.84),
        ],
    )


def answering(*bodies: bytes) -> tuple[httpx2.AsyncClient, list[httpx2.Request]]:
    """An HTTP client whose feed answers with `bodies` in turn, and the requests it got."""
    requests: list[httpx2.Request] = []

    def feed(request: httpx2.Request) -> httpx2.Response:
        """Answer with the next body."""
        requests.append(request)
        return httpx2.Response(200, content=bodies[len(requests) - 1])

    return fetching.make_http_client(transport=httpx2.MockTransport(feed)), requests


def run_log_for(session_factory: SessionFactory) -> fetching.RunLog:
    """A real run log, with the clock a few seconds after the beat."""
    return fetching.RunLog(
        session_factory, "collector-a", FakeClock(BEAT + datetime.timedelta(seconds=3))
    )


async def fetch_log_rows(session_factory: SessionFactory) -> list[FetchLog]:
    """Every `fetch_log` row, oldest beat first."""
    async with session_factory() as session:
        query = sqlalchemy.select(FetchLog).order_by(FetchLog.scheduled_at)
        return list((await session.scalars(query)).all())


async def station_rows(session_factory: SessionFactory) -> dict[int, Station]:
    """Every `stations` row, by station id."""
    async with session_factory() as session:
        rows = (await session.scalars(sqlalchemy.select(Station))).all()
    return {row.station_id: row for row in rows}


async def test_a_status_fetch_saves_the_raw_body_once_under_its_own_timestamp(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    body = status_body(STAMP)
    client, requests = answering(body)

    with structlog.testing.capture_logs() as logs:
        async with client:
            await stations.fetch_status(
                BEAT, client=client, store=store, run_log=run_log_for(session_factory)
            )

    assert str(requests[0].url) == stations.STATUS_URL
    assert list(store.objects) == ["velib/station_status/2026/12/12/20261212T091447Z.json.gz"]
    assert gzip.decompress(store.objects[stations.status_name(STAMP)]) == body
    [line] = [line for line in logs if line["event"] == "fetch_succeeded"]
    assert (line["feed"], line["saved"], line["data_age_seconds"]) == ("station_status", True, 16.0)
    [row] = await fetch_log_rows(session_factory)
    assert (row.feed, row.ok, row.saved, row.data_timestamp) == (
        "station_status",
        True,
        True,
        STAMP,
    )


async def test_a_fetch_that_gets_the_same_copy_again_saves_nothing_new(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    first = status_body(STAMP)
    # Same timestamp, different bytes: proves the first file is never overwritten.
    second = first.replace(b'"ttl": 3600', b'"ttl": 60')
    client, _ = answering(first, second)
    run_log = run_log_for(session_factory)

    async with client:
        await stations.fetch_status(BEAT, client=client, store=store, run_log=run_log)
        await stations.fetch_status(
            BEAT + datetime.timedelta(minutes=1), client=client, store=store, run_log=run_log
        )

    assert len(store.objects) == 1
    assert gzip.decompress(store.objects[stations.status_name(STAMP)]) == first
    rows = await fetch_log_rows(session_factory)
    assert [(row.ok, row.saved, row.data_timestamp) for row in rows] == [
        (True, True, STAMP),
        (True, False, STAMP),
    ]


async def test_a_feed_that_keeps_failing_is_recorded_and_nothing_is_saved(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    tries: list[httpx2.Request] = []

    def broken_feed(request: httpx2.Request) -> httpx2.Response:
        tries.append(request)
        return httpx2.Response(503)

    with structlog.testing.capture_logs() as logs:
        async with fetching.make_http_client(transport=httpx2.MockTransport(broken_feed)) as client:
            await stations.fetch_status(
                BEAT, client=client, store=store, run_log=run_log_for(session_factory)
            )

    assert len(tries) == 3
    assert store.objects == {}
    [line] = [line for line in logs if line["event"] == "fetch_failed"]
    assert line["error"].startswith("HTTPStatusError: ")
    [row] = await fetch_log_rows(session_factory)
    assert (row.ok, row.saved) == (False, False)
    assert row.error is not None
    assert "503" in row.error


async def test_a_body_that_is_not_the_feed_is_recorded_as_a_failure(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    bodies = [
        b"<html>maintenance</html>",
        b'{"lastUpdatedOther": "soon", "data": {"stations": [{}]}}',
        b'{"lastUpdatedOther": 1797066887, "data": {"stations": []}}',
    ]
    client, _ = answering(*bodies)
    run_log = run_log_for(session_factory)

    async with client:
        for minute in range(len(bodies)):
            await stations.fetch_status(
                BEAT + datetime.timedelta(minutes=minute),
                client=client,
                store=store,
                run_log=run_log,
            )

    assert store.objects == {}
    rows = await fetch_log_rows(session_factory)
    assert [(row.ok, row.saved) for row in rows] == [(False, False)] * 3
    assert all(row.error and row.error.startswith("ValidationError: ") for row in rows)


class RefusingStore(MemoryObjectStore):
    """A bucket whose uploads always fail with the error it was given."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    async def create(self, name: str, data: bytes) -> bool:
        """Always fail."""
        raise self.error


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        # Google Cloud Storage reporting an outage.
        (
            google.api_core.exceptions.ServiceUnavailable("bucket unavailable"),
            "ServiceUnavailable: 503 bucket unavailable",
        ),
        # Google's login library failing to renew the pod's identity: a different error family.
        (
            google.auth.exceptions.RefreshError("token refresh failed"),
            "RefreshError: token refresh failed",
        ),
    ],
)
async def test_a_storage_error_is_recorded_as_a_failure_and_does_not_raise(
    session_factory: SessionFactory, error: Exception, reason: str
) -> None:
    client, _ = answering(status_body(STAMP))

    async with client:
        await stations.fetch_status(
            BEAT, client=client, store=RefusingStore(error), run_log=run_log_for(session_factory)
        )

    [row] = await fetch_log_rows(session_factory)
    assert (row.ok, row.saved) == (False, False)
    assert row.error == reason


def test_status_names_sort_in_time_order_across_a_day_boundary() -> None:
    late = datetime.datetime(2026, 12, 12, 23, 59, 59, tzinfo=datetime.UTC)
    stamps = [late + datetime.timedelta(seconds=s) for s in (0, 1, 61, 3600 * 30)]
    names = [stations.status_name(stamp) for stamp in stamps]

    assert sorted(names) == names
    assert names[1] == "velib/station_status/2026/12/13/20261213T000000Z.json.gz"
    paris = datetime.timezone(datetime.timedelta(hours=1))
    assert stations.status_name(late.astimezone(paris)) == names[0]


async def test_fetch_information_saves_one_file_per_day_and_keeps_the_station_list(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    next_day_stamp = STAMP + datetime.timedelta(days=1)
    client, _ = answering(
        information_body(STAMP, capacity=35),
        information_body(STAMP, capacity=35),
        information_body(next_day_stamp, capacity=40),
    )
    run_log = run_log_for(session_factory)

    async with client:
        await stations.fetch_information(
            BEAT, client=client, store=store, run_log=run_log, session_factory=session_factory
        )
        first = await station_rows(session_factory)
        await stations.fetch_information(
            BEAT + datetime.timedelta(hours=1),
            client=client,
            store=store,
            run_log=run_log,
            session_factory=session_factory,
        )
        await stations.fetch_information(
            NEXT_DAY_BEAT,
            client=client,
            store=store,
            run_log=run_log,
            session_factory=session_factory,
        )

    assert sorted(store.objects) == [
        "velib/station_information/20261212.json.gz",
        "velib/station_information/20261213.json.gz",
    ]
    godard = first[213688169]
    assert (godard.station_code, godard.name, godard.capacity) == (
        "88169",
        "Benjamin Godard - Victor Hugo",
        35,
    )
    assert (godard.latitude, godard.longitude, godard.listed_at) == (48.865983, 2.275725, STAMP)
    assert first[4294967301].latitude == 48.84
    latest = await station_rows(session_factory)
    assert (latest[213688169].capacity, latest[213688169].listed_at) == (40, next_day_stamp)
    assert len(latest) == 2
    rows = await fetch_log_rows(session_factory)
    assert [(row.feed, row.ok, row.saved) for row in rows] == [
        (Feed.STATION_INFORMATION, True, True),
        (Feed.STATION_INFORMATION, True, False),
        (Feed.STATION_INFORMATION, True, True),
    ]
    assert rows[2].data_timestamp == next_day_stamp


async def test_a_second_information_fetch_on_the_same_day_still_syncs_the_stations(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    client, _ = answering(information_body(STAMP, capacity=35))
    # The other collector copy already saved today's file; this copy starts up afterwards.
    await store.create(
        stations.information_name(BEAT.date()),
        gzip.compress(information_body(STAMP, capacity=35), mtime=0),
    )

    async with client:
        await stations.fetch_information(
            BEAT,
            client=client,
            store=store,
            run_log=run_log_for(session_factory),
            session_factory=session_factory,
        )

    assert len(await station_rows(session_factory)) == 2
    [row] = await fetch_log_rows(session_factory)
    assert (row.ok, row.saved) == (True, False)


async def test_a_station_list_file_that_fails_validation_is_logged_and_writes_nothing(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    broken = b'{"data": {"stations": [{"station_id": 213688169}]}}'  # no file timestamp
    name = stations.information_name(BEAT.date())
    await store.create(name, gzip.compress(broken, mtime=0))

    with structlog.testing.capture_logs() as logs:
        await stations.sync_stations(store=store, session_factory=session_factory)

    [line] = [line for line in logs if line["event"] == "station_list_invalid"]
    assert (line["log_level"], line["name"]) == ("error", name)
    assert await station_rows(session_factory) == {}


async def test_sync_with_no_station_list_yet_does_nothing(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await stations.sync_stations(store=store, session_factory=session_factory)

    assert await station_rows(session_factory) == {}


def in_milliseconds(body: bytes) -> bytes:
    """`body` with its file timestamp written in milliseconds instead of seconds."""
    parsed = json.loads(body)
    parsed["lastUpdatedOther"] *= 1000
    return json.dumps(parsed).encode()


async def test_a_timestamp_in_milliseconds_is_recorded_as_a_failure_and_saves_nothing(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    status = in_milliseconds(status_body(STAMP))
    information = in_milliseconds(information_body(STAMP, capacity=35))
    client, _ = answering(status, information)
    run_log = run_log_for(session_factory)

    async with client:
        await stations.fetch_status(BEAT, client=client, store=store, run_log=run_log)
        await stations.fetch_information(
            BEAT, client=client, store=store, run_log=run_log, session_factory=session_factory
        )

    assert store.objects == {}
    rows = await fetch_log_rows(session_factory)
    assert sorted((row.feed, row.ok, row.saved) for row in rows) == [
        (Feed.STATION_INFORMATION, False, False),
        (Feed.STATION_STATUS, False, False),
    ]
    assert all(row.error and row.error.startswith("ValidationError: ") for row in rows)
    assert await station_rows(session_factory) == {}


async def test_fetch_information_still_syncs_the_saved_list_after_a_failed_fetch(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await store.create(
        stations.information_name(BEAT.date()),
        gzip.compress(information_body(STAMP, capacity=35), mtime=0),
    )

    def broken_feed(_request: httpx2.Request) -> httpx2.Response:
        """Fail every try."""
        return httpx2.Response(500)

    async with fetching.make_http_client(transport=httpx2.MockTransport(broken_feed)) as client:
        await stations.fetch_information(
            BEAT,
            client=client,
            store=store,
            run_log=run_log_for(session_factory),
            session_factory=session_factory,
        )

    assert len(await station_rows(session_factory)) == 2
    [row] = await fetch_log_rows(session_factory)
    assert (row.feed, row.ok) == (Feed.STATION_INFORMATION, False)


async def test_one_bad_station_entry_skips_only_that_station_and_duplicates_keep_the_last(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    no_capacity = information_entry(4294967301, name="Place de la Nation", capacity=20)
    del no_capacity["capacity"]
    entries = [
        information_entry(213688169, name="Benjamin Godard - Victor Hugo", capacity=35),
        no_capacity,
        information_entry(213688169, name="Benjamin Godard - Victor Hugo", capacity=36),
    ]
    name = stations.information_name(BEAT.date())
    await store.create(name, gzip.compress(feed_body(STAMP, entries), mtime=0))

    with structlog.testing.capture_logs() as logs:
        await stations.sync_stations(store=store, session_factory=session_factory)

    synced = await station_rows(session_factory)
    assert list(synced) == [213688169]
    assert synced[213688169].capacity == 36
    [line] = [line for line in logs if line["event"] == "station_entry_invalid"]
    assert (line["log_level"], line["name"], line["skipped"]) == ("warning", name, 1)


async def test_station_entries_the_database_would_refuse_are_skipped(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    def nation(**fields: object) -> dict[str, object]:
        """The Nation station with `fields` overriding what the feed sent."""
        return {**information_entry(4294967301, name="Place de la Nation", capacity=20), **fields}

    refused = [
        nation(capacity=2**31),
        nation(capacity=-1),
        nation(station_id=2**63),
        nation(station_id=True),
        nation(station_id="222"),
        nation(lat=91.0),
        nation(lon=-180.5),
        nation(name="Nation\x00"),
        nation(stationCode="12\x0034"),
        "not a station",
        None,
    ]
    good = information_entry(213688169, name="Benjamin Godard - Victor Hugo", capacity=35)
    name = stations.information_name(BEAT.date())
    await store.create(name, gzip.compress(feed_body(STAMP, [good, *refused]), mtime=0))

    with structlog.testing.capture_logs() as logs:
        await stations.sync_stations(store=store, session_factory=session_factory)

    assert list(await station_rows(session_factory)) == [213688169]
    [line] = [line for line in logs if line["event"] == "station_entry_invalid"]
    assert line["skipped"] == len(refused)


async def test_a_file_timestamp_before_2020_is_recorded_as_a_failure(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    client, _ = answering(feed_body(datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC), [{}]))

    async with client:
        await stations.fetch_status(
            BEAT, client=client, store=store, run_log=run_log_for(session_factory)
        )

    assert store.objects == {}
    [row] = await fetch_log_rows(session_factory)
    assert (row.ok, row.saved) == (False, False)
