"""The collector program: every job wired to its timer, and a clean stop."""

import asyncio
import datetime
import importlib.metadata
import os
import signal
from collections.abc import Mapping, Sequence

import httpx2
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.fakes import MemoryObjectStore, VirtualClock
from tests.feeds import feed_body, information_entry, put_status, status_entry
from tests.open_meteo_fake import FakeOpenMeteo, all_bodies
from velib import db, flows
from velib.collector import fetching, main, stations
from velib.collector.schedule import next_beat
from velib.config import Settings
from velib.models import FetchLog, Flow, Station, StationHour, StationStatus, WeatherForecast

UTC = datetime.UTC
# Ten seconds before 13:50, a beat of the heartbeat, the minute fetch and the weather fetch.
START = datetime.datetime(2026, 12, 12, 13, 49, 50, tzinfo=UTC)
BEAT = datetime.datetime(2026, 12, 12, 13, 50, tzinfo=UTC)
FLOWS_BEAT = datetime.datetime(2026, 12, 12, 13, 52, tzinfo=UTC)
TIDY_BEAT = datetime.datetime(2026, 12, 12, 14, 1, tzinfo=UTC)
STATION_LIST_BEAT = datetime.datetime(2026, 12, 13, 0, 5, tzinfo=UTC)
MINUTE = datetime.timedelta(minutes=1)
HALF_A_MINUTE = datetime.timedelta(seconds=30)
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
    # Raw files saved before this copy started: the start-up catch-up must turn them
    # into rows. Between the two, one bike was returned.
    earlier = datetime.datetime(2026, 12, 12, 13, 40, tzinfo=UTC)
    await put_status(
        store,
        earlier - MINUTE,
        [status_entry(GODARD, mechanical=6, ebikes=2, docks=27, last_reported=earlier)],
    )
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
                # Every loop is waiting for its first beat. Check when each one is due.
                await clock.until_parked(len(jobs))
                first_beats = clock.wake_times()
                # 13:50 arrives: the heartbeat, the minute fetch and the weather fetch run.
                clock.advance_to(BEAT)
                await clock.until_parked(len(jobs))
                # 14:01 arrives: tidy's beat (and the late 13:51 minute fetch and
                # 13:52 flows run). Once those are done, check when each loop is
                # due for its second beat.
                clock.advance_to(TIDY_BEAT)
                await clock.until_parked(len(jobs))
                second_beats = clock.wake_times()
                # 14:02 arrives: Kubernetes asks for a stop while that minute's
                # fetch is still running.
                clock.advance_to(TIDY_BEAT + MINUTE)
                stop.set()
                await running

    # The first beat of each loop: three at 13:50 (heartbeat, minute fetch, weather),
    # the hourly roll-up half a minute into a minute, flows seven minutes after the
    # last quarter hour, tidy one minute after the next one, the station list early
    # next day.
    assert first_beats == [
        BEAT,
        BEAT,
        BEAT,
        BEAT + HALF_A_MINUTE,
        FLOWS_BEAT,
        TIDY_BEAT,
        STATION_LIST_BEAT,
    ]
    # The second beat pins four periods: 15 seconds, a minute, 15 minutes, an hour.
    # The station list's loop hasn't woken yet, so its entry is still its first beat.
    assert second_beats == [
        TIDY_BEAT + datetime.timedelta(seconds=15),
        TIDY_BEAT + HALF_A_MINUTE,
        TIDY_BEAT + MINUTE,
        FLOWS_BEAT + datetime.timedelta(minutes=15),
        TIDY_BEAT + datetime.timedelta(minutes=15),
        BEAT + datetime.timedelta(hours=1),
        STATION_LIST_BEAT,
    ]
    # Its period is pinned without running a whole day: the beat after 00:05 is
    # 00:05 one day later (12 hours or 2 days would give another time).
    [station_list] = [timed for timed in jobs if timed.name == "station_information"]
    assert next_beat(
        STATION_LIST_BEAT, station_list.period, station_list.offset
    ) == STATION_LIST_BEAT + datetime.timedelta(days=1)
    events = [line["event"] for line in logs]
    assert events[0] == "collector_started"
    assert events[-1] == "collector_stopped"
    assert not [line for line in logs if line["log_level"] in ("error", "critical")]
    # Raw files: the two earlier status files and the one fetched at 13:50 (the later
    # fetches got the same copy again), today's station list, and the five parts of
    # the 13:50 weather fetch.
    assert len(await store.list_names(stations.STATUS_PREFIX)) == 3
    assert len(await store.list_names(stations.INFORMATION_PREFIX)) == 1
    assert len(await store.list_names("weather/")) == 5
    # Each fetch that ran was recorded as a success, and the jobs in flight finished.
    async with session_factory() as session:
        outcomes = (
            await session.execute(
                sqlalchemy.select(FetchLog.feed, FetchLog.scheduled_at, FetchLog.ok)
            )
        ).all()
    assert sorted(outcomes) == [
        ("station_information", START, True),
        ("station_status", BEAT, True),
        ("station_status", BEAT + MINUTE, True),
        ("station_status", TIDY_BEAT + MINUTE, True),
        ("weather", BEAT, True),
    ]
    # Rows: the station list, the forecast, and two marks: 13:45 from the earlier
    # file (the start-up catch-up) and 14:00 from the 13:50 fetch (tidy's own beat).
    assert await count(session_factory, Station) == 1
    assert await count(session_factory, WeatherForecast) > 0
    async with session_factory() as session:
        marks = (
            await session.scalars(sqlalchemy.select(StationStatus.ts).order_by(StationStatus.ts))
        ).all()
    assert marks == [
        datetime.datetime(2026, 12, 12, 13, 45, tzinfo=UTC),
        datetime.datetime(2026, 12, 12, 14, 0, tzinfo=UTC),
    ]
    # Flows: the 13:45 mark, built at 13:52 from the two earlier files. The 14:00
    # mark isn't ready before 14:06.
    async with session_factory() as session:
        flow_rows = (await session.scalars(sqlalchemy.select(Flow))).all()
    assert [(row.ts, row.pickups, row.returns, row.steps) for row in flow_rows] == [
        (datetime.datetime(2026, 12, 12, 13, 45, tzinfo=UTC), 0, 1, 1)
    ]
    # The liveness probe's file was touched.
    assert settings.heartbeat_file.exists()


async def test_the_collector_builds_a_finished_hour_on_the_hourly_beat(
    store: MemoryObjectStore, session_factory: SessionFactory, settings: Settings
) -> None:
    # The four 15-minute rows of the hour that ended at 13:00 are in both tables, as
    # the tidy and flows jobs of an earlier copy left them. No hourly row exists yet.
    hour = datetime.datetime(2026, 12, 12, 13, 0, tzinfo=UTC)
    marks = [hour - 15 * MINUTE * back for back in range(4)]
    async with session_factory() as session, session.begin():
        await db.upsert(
            session,
            StationStatus,
            [
                {
                    "station_id": GODARD,
                    "ts": mark,
                    "reading_at": mark,
                    "bikes": 9,
                    "docks": 26,
                    "mechanical": 7,
                    "ebikes": 2,
                    "is_installed": True,
                    "is_renting": True,
                    "is_returning": True,
                    "last_reported": mark,
                    "is_dead": False,
                    "readings_got": 15,
                    "readings_empty": 0,
                    "readings_full": 0,
                }
                for mark in marks
            ],
        )
        await db.upsert(
            session,
            Flow,
            [
                {
                    "station_id": GODARD,
                    "ts": mark,
                    "pickups": 2,
                    "returns": 1,
                    "truck_in": 0,
                    "truck_out": 0,
                    "steps": 15,
                }
                for mark in marks
            ],
        )
    clock = VirtualClock(START)
    stop = asyncio.Event()

    with structlog.testing.capture_logs() as logs:
        async with fetching.make_http_client(transport=httpx2.MockTransport(FakeFeeds())) as client:
            jobs = main.timetable(
                settings, clock=clock, store=store, client=client, session_factory=session_factory
            )
            running = asyncio.create_task(main.run(jobs, stop=stop, clock=clock))
            async with asyncio.timeout(30):
                # Start-up is over and every loop waits for its first beat: the hourly
                # build is not part of start-up, so the table is still empty.
                await clock.until_parked(len(jobs))
                before_the_beat = await count(session_factory, StationHour)
                # 13:50:30 arrives: the hourly job's first beat.
                clock.advance_to(BEAT + HALF_A_MINUTE)
                await clock.until_parked(len(jobs))
                stop.set()
                await running

    assert before_the_beat == 0
    async with session_factory() as session:
        built = (await session.scalars(sqlalchemy.select(StationHour))).all()
    assert [
        (row.station_id, row.ts, row.pickups, row.returns, row.flow_marks, row.status_marks)
        for row in built
    ] == [(GODARD, hour, 8, 4, 4, 4)]
    assert [line["new_hours"] for line in logs if line["event"] == "hours_built"] == [1]
    assert not [line for line in logs if line["log_level"] in ("error", "critical")]


async def test_a_failing_flows_job_stops_neither_the_fetches_nor_the_station_rows(
    store: MemoryObjectStore,
    session_factory: SessionFactory,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    earlier = datetime.datetime(2026, 12, 12, 13, 40, tzinfo=UTC)
    await put_status(store, earlier - MINUTE, status_at(earlier - MINUTE))
    await put_status(store, earlier, status_at(earlier))

    def broken(*_args: object) -> list[dict[str, object]]:
        raise RuntimeError("flows are broken")

    monkeypatch.setattr(flows, "flow_rows", broken)
    clock = VirtualClock(START)
    stop = asyncio.Event()

    with structlog.testing.capture_logs() as logs:
        async with fetching.make_http_client(transport=httpx2.MockTransport(FakeFeeds())) as client:
            jobs = main.timetable(
                settings, clock=clock, store=store, client=client, session_factory=session_factory
            )
            running = asyncio.create_task(main.run(jobs, stop=stop, clock=clock))
            async with asyncio.timeout(30):
                # Through the flows beats of 13:52 and 14:07 and tidy's beat of 14:01.
                for moment in (BEAT, FLOWS_BEAT, TIDY_BEAT, FLOWS_BEAT + 15 * MINUTE):
                    await clock.until_parked(len(jobs))
                    clock.advance_to(moment)
                await clock.until_parked(len(jobs))
                stop.set()
                await running

    # Flows failed on both of its beats, and wrote nothing.
    failed = [(line["job"], line["beat"]) for line in logs if line["event"] == "job_failed"]
    assert failed == [
        ("flows", FLOWS_BEAT.isoformat()),
        ("flows", (FLOWS_BEAT + 15 * MINUTE).isoformat()),
    ]
    assert await count(session_factory, Flow) == 0
    # Everything else carried on: tidy built both marks, on its start-up run and on
    # its own beat after the first flows failure, and every minute fetch succeeded.
    async with session_factory() as session:
        marks = (
            await session.scalars(sqlalchemy.select(StationStatus.ts).order_by(StationStatus.ts))
        ).all()
        fetches = (
            await session.execute(
                sqlalchemy.select(FetchLog.scheduled_at, FetchLog.ok)
                .where(FetchLog.feed == "station_status")
                .order_by(FetchLog.scheduled_at)
            )
        ).all()
    assert marks == [
        datetime.datetime(2026, 12, 12, 13, 45, tzinfo=UTC),
        datetime.datetime(2026, 12, 12, 14, 0, tzinfo=UTC),
    ]
    assert [ok for _, ok in fetches] == [True] * len(fetches)
    # (The test clock jumps several minutes at a time, so only some minutes have a fetch.)
    assert [beat for beat, _ in fetches][-1] > FLOWS_BEAT
    assert events_after(logs, "job_failed", "mark_built")


def events_after(logs: Sequence[Mapping[str, object]], first: str, then: str) -> bool:
    """Whether a `then` event was logged after the first `first` event."""
    names = [line["event"] for line in logs]
    return then in names[names.index(first) + 1 :]


async def test_a_job_still_running_long_after_a_stop_is_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main, "SHUTDOWN_SECONDS", 0.05)
    clock = VirtualClock(START)
    stop = asyncio.Event()
    started = asyncio.Event()

    async def catch_up(_beat: datetime.datetime) -> None:
        """A long rebuild that would outlive the 60 seconds Kubernetes allows."""
        started.set()
        await asyncio.Event().wait()

    slow = main.Timed(
        "tidy",
        catch_up,
        period=datetime.timedelta(minutes=15),
        offset=datetime.timedelta(0),
        run_limit_seconds=600,
    )

    with structlog.testing.capture_logs() as logs:
        running = asyncio.create_task(main.run([slow], stop=stop, clock=clock))
        async with asyncio.timeout(5):
            await started.wait()
            stop.set()
            await running

    assert [line["event"] for line in logs][-2:] == ["jobs_cut_off_at_stop", "collector_stopped"]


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
