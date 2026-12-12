"""The collector program: every job wired to its timer, and a clean stop."""

import asyncio
import datetime
import importlib.metadata
import os
import signal

import httpx2
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.fakes import MemoryObjectStore, VirtualClock
from tests.feeds import feed_body, information_entry, put_status, status_entry
from tests.open_meteo_fake import FakeOpenMeteo, all_bodies
from velib.collector import fetching, main, stations
from velib.config import Settings
from velib.models import FetchLog, Station, StationStatus, WeatherForecast

UTC = datetime.UTC
# Ten seconds before 13:50, a beat of the heartbeat, the minute fetch and the weather fetch.
START = datetime.datetime(2026, 12, 12, 13, 49, 50, tzinfo=UTC)
BEAT = datetime.datetime(2026, 12, 12, 13, 50, tzinfo=UTC)
GODARD = 213688169

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def status_at(stamp: datetime.datetime) -> list[dict[str, object]]:
    """One station's reading, last reported a minute before `stamp`."""
    reported = stamp - datetime.timedelta(minutes=1)
    return [status_entry(GODARD, mechanical=7, ebikes=2, docks=26, last_reported=reported)]


class FakeFeeds:
    """Vélib' and Open-Meteo in one fake: each request is answered by its address."""

    def __init__(self) -> None:
        self.weather = FakeOpenMeteo(all_bodies())

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Answer the two Vélib' files here and pass anything else to the weather fake."""
        url = str(request.url)
        if url == stations.STATUS_URL:
            stamp = BEAT - datetime.timedelta(seconds=15)
            return httpx2.Response(200, content=feed_body(stamp, status_at(stamp)))
        if url == stations.INFORMATION_URL:
            listing = [information_entry(GODARD, name="Benjamin Godard - Victor Hugo", capacity=35)]
            return httpx2.Response(200, content=feed_body(START, listing))
        return self.weather(request)


async def count(session_factory: SessionFactory, model: type) -> int:
    """How many rows `model`'s table holds."""
    async with session_factory() as session:
        return len((await session.scalars(sqlalchemy.select(model))).all())


async def test_the_collector_runs_every_job_on_its_beat_and_stops_when_asked(
    store: MemoryObjectStore, session_factory: SessionFactory, settings: Settings
) -> None:
    # A raw file saved before this copy started: the start-up catch-up must turn it into rows.
    earlier = datetime.datetime(2026, 12, 12, 13, 40, tzinfo=UTC)
    await put_status(store, earlier, status_at(earlier))
    clock = VirtualClock(START)
    stop = asyncio.Event()

    with structlog.testing.capture_logs() as logs:
        async with fetching.make_http_client(transport=httpx2.MockTransport(FakeFeeds())) as client:
            jobs = main.timetable(
                settings, clock=clock, store=store, client=client, session_factory=session_factory
            )
            running = asyncio.create_task(main.run(jobs, stop=stop, clock=clock))
            async with asyncio.timeout(30):
                # Every loop is waiting for its first beat; then 13:50 arrives, and
                # Kubernetes asks for a stop while that beat's jobs are still running.
                await clock.until_parked(len(jobs))
                clock.advance_to(BEAT)
                stop.set()
                await running

    events = [line["event"] for line in logs]
    assert events[0] == "collector_started"
    assert events[-1] == "collector_stopped"
    assert not [line for line in logs if line["log_level"] in ("error", "critical")]
    # Raw files: the earlier status file and the one fetched at 13:50, today's
    # station list, and the five parts of the 13:50 weather fetch.
    assert len(await store.list_names(stations.STATUS_PREFIX)) == 2
    assert len(await store.list_names(stations.INFORMATION_PREFIX)) == 1
    assert len(await store.list_names("weather/")) == 5
    # Each fetch that ran was recorded as a success, and the jobs in flight finished.
    async with session_factory() as session:
        outcomes = (await session.execute(sqlalchemy.select(FetchLog.feed, FetchLog.ok))).all()
    assert sorted(outcomes) == [
        ("station_information", True),
        ("station_status", True),
        ("weather", True),
    ]
    # Rows: the station list, the 13:45 mark rebuilt at start-up, and the forecast.
    assert await count(session_factory, Station) == 1
    async with session_factory() as session:
        marks = (await session.scalars(sqlalchemy.select(StationStatus.ts))).all()
    assert marks == [datetime.datetime(2026, 12, 12, 13, 45, tzinfo=UTC)]
    assert await count(session_factory, WeatherForecast) > 0
    # The liveness probe's file was touched.
    assert settings.heartbeat_file.exists()


async def test_a_stop_signal_from_kubernetes_sets_the_stop_event() -> None:
    loop = asyncio.get_running_loop()
    stop = main.stop_on_signals()
    try:
        assert not stop.is_set()
        os.kill(os.getpid(), signal.SIGTERM)
        async with asyncio.timeout(5):
            await stop.wait()
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        loop.remove_signal_handler(signal.SIGINT)


def test_the_velib_collector_command_starts_the_program() -> None:
    [command] = importlib.metadata.entry_points(group="console_scripts", name="velib-collector")

    assert command.load() is main.main
