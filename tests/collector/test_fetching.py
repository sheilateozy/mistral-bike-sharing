"""What every feed fetch shares: one GET with retries, and the record of each fetch."""

import asyncio
import datetime

import httpx2
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.support.fakes import FakeClock
from velib.collector import fetching
from velib.shared import database
from velib.shared.database_tables import Feed, FetchLog

BEAT = datetime.datetime(2026, 12, 12, 14, 1, tzinfo=datetime.UTC)
URL = "https://feed.example/station_status.json"

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def client_answering(handler: httpx2.MockTransport) -> httpx2.AsyncClient:
    """The collector's own HTTP client, wired to a fake feed instead of the network."""
    return fetching.make_http_client(transport=handler)


async def fetch_log_rows(session_factory: SessionFactory) -> list[FetchLog]:
    """Every row of `fetch_log`, read back from the database."""
    async with session_factory() as session:
        return list((await session.scalars(sqlalchemy.select(FetchLog))).all())


async def test_get_retries_a_failed_try_and_returns_the_body() -> None:
    calls: list[httpx2.Request] = []

    def feed(request: httpx2.Request) -> httpx2.Response:
        """Fail with a server error, then a dropped connection, then answer."""
        calls.append(request)
        if len(calls) == 1:
            return httpx2.Response(503)
        if len(calls) == 2:
            raise httpx2.ConnectError("connection refused")
        return httpx2.Response(200, content=b'{"ok": true}')

    async with client_answering(httpx2.MockTransport(feed)) as client:
        body = await fetching.get(client, URL, params={"models": "best_match"})

    assert body == b'{"ok": true}'
    assert len(calls) == 3
    assert calls[0].url.params["models"] == "best_match"
    # A generic name for the program: never a person, an email or a project.
    assert calls[0].headers["user-agent"] == "velib-collector/0.1"


async def test_get_gives_up_after_three_tries() -> None:
    calls: list[httpx2.Request] = []

    def feed(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(500)

    async with client_answering(httpx2.MockTransport(feed)) as client:
        with pytest.raises(httpx2.HTTPStatusError):
            await fetching.get(client, URL)

    assert len(calls) == 3


async def test_get_does_not_retry_an_answer_that_a_retry_cannot_fix() -> None:
    calls: list[httpx2.Request] = []

    def feed(request: httpx2.Request) -> httpx2.Response:
        """Say the address is wrong: asking again in two seconds won't change that."""
        calls.append(request)
        return httpx2.Response(404)

    async with client_answering(httpx2.MockTransport(feed)) as client:
        with pytest.raises(httpx2.HTTPStatusError):
            await fetching.get(client, URL)

    assert len(calls) == 1


async def test_a_try_that_hangs_is_cut_off_and_counts_as_a_failed_try(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fetching, "TRY_SECONDS", 0.01)
    calls: list[httpx2.Request] = []

    async def feed(request: httpx2.Request) -> httpx2.Response:
        """Never answer the first two tries."""
        calls.append(request)
        if len(calls) < 3:
            await asyncio.Event().wait()
        return httpx2.Response(200, content=b"late but fine")

    async with client_answering(httpx2.MockTransport(feed)) as client:
        body = await fetching.get(client, URL)

    assert body == b"late but fine"
    assert len(calls) == 3


async def test_a_successful_fetch_is_logged_and_saved_with_how_late_the_data_was(
    session_factory: SessionFactory,
) -> None:
    clock = FakeClock(BEAT + datetime.timedelta(seconds=2))
    run_log = fetching.RunLog(session_factory, "collector-a", clock)
    data_timestamp = BEAT - datetime.timedelta(seconds=40)

    with structlog.testing.capture_logs() as logs:
        await run_log.succeeded(
            Feed.STATION_STATUS, BEAT, saved=True, data_timestamp=data_timestamp
        )

    [line] = logs
    assert line["event"] == "fetch_succeeded"
    assert line["feed"] == "station_status"
    assert line["saved"] is True
    assert line["data_age_seconds"] == 42.0
    [row] = await fetch_log_rows(session_factory)
    assert (row.feed, row.scheduled_at, row.collector) == ("station_status", BEAT, "collector-a")
    assert (row.ok, row.saved, row.error) == (True, True, None)
    assert row.finished_at == clock.now()
    assert row.data_timestamp == data_timestamp
    assert row.data_age_seconds == 42.0


async def test_a_failed_fetch_is_logged_as_an_error_and_saved_with_its_reason(
    session_factory: SessionFactory,
) -> None:
    run_log = fetching.RunLog(session_factory, "collector-a", FakeClock(BEAT))

    with structlog.testing.capture_logs() as logs:
        await run_log.failed(Feed.WEATHER, BEAT, "HTTPStatusError: 500")

    [line] = logs
    assert (line["event"], line["log_level"]) == ("fetch_failed", "error")
    assert (line["feed"], line["error"]) == ("weather", "HTTPStatusError: 500")
    [row] = await fetch_log_rows(session_factory)
    assert (row.feed, row.ok, row.saved, row.error) == (
        "weather",
        False,
        False,
        "HTTPStatusError: 500",
    )
    assert row.data_timestamp is None
    assert row.data_age_seconds is None


async def test_recording_the_same_beat_twice_keeps_one_row(session_factory: SessionFactory) -> None:
    run_log = fetching.RunLog(session_factory, "collector-a", FakeClock(BEAT))

    await run_log.failed(Feed.STATION_STATUS, BEAT, "first try")
    await run_log.succeeded(Feed.STATION_STATUS, BEAT, saved=False, data_timestamp=BEAT)

    [row] = await fetch_log_rows(session_factory)
    assert (row.ok, row.error) == (True, None)


async def test_a_database_outage_never_stops_a_fetch_from_being_logged() -> None:
    # Nothing listens on port 1, so every connection is refused at once.
    engine = database.make_engine("postgresql+psycopg://nobody@127.0.0.1:1/nothing")
    run_log = fetching.RunLog(database.make_session_factory(engine), "collector-a", FakeClock(BEAT))

    with structlog.testing.capture_logs() as logs:
        await run_log.succeeded(Feed.STATION_STATUS, BEAT, saved=True, data_timestamp=BEAT)
    await engine.dispose()

    assert [line["event"] for line in logs] == ["fetch_succeeded", "fetch_log_write_failed"]


async def test_a_database_that_hangs_is_given_up_on_and_the_fetch_is_still_logged(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fetching, "FETCH_LOG_WRITE_SECONDS", 0.2)
    run_log = fetching.RunLog(session_factory, "collector-a", FakeClock(BEAT))

    # Another connection holds the table, so the write can connect but never finish.
    async with engine.connect() as blocker:
        await blocker.execute(sqlalchemy.text("LOCK TABLE fetch_log IN ACCESS EXCLUSIVE MODE"))
        with structlog.testing.capture_logs() as logs:
            await run_log.succeeded(Feed.STATION_STATUS, BEAT, saved=True, data_timestamp=None)
        await blocker.rollback()

    assert [line["event"] for line in logs] == ["fetch_succeeded", "fetch_log_write_failed"]
    assert logs[0]["data_age_seconds"] is None
    assert await fetch_log_rows(session_factory) == []
