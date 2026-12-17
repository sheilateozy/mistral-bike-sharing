"""The collector program: every job on its own timer, until Kubernetes says stop.

One always-on process runs seven small loops side by side:

- every minute: fetch the Vélib' station feed and save the raw file;
- one minute after each quarter hour: build the 15-minute rows from the raw files;
- seven minutes after each quarter hour: build the 15-minute flow rows (pickups and
  returns) from the same raw files, once the minutes after the mark are in;
- every minute, at 30 seconds past: bring the hourly tables up to the 15-minute
  tables, which builds each new hour once its last flow rows are in;
- once an hour at 50 past: fetch the weather forecast;
- once a day: fetch the station list;
- every 15 seconds: touch the heartbeat file, which the liveness probe checks.

Two copies of this program run at once. They don't talk to each other: the bucket
refuses a second save of the same raw file, and every database write is an upsert,
so doing the same work twice is harmless.
"""

import asyncio
import dataclasses
import datetime
import functools
import signal
from collections.abc import Awaitable, Callable

import httpx2
import sqlalchemy.ext.asyncio
import structlog

from velib.collector import fetching
from velib.collector.feeds import stations, weather
from velib.collector.schedule import Clock, SystemClock, run_every, run_job
from velib.collector.tables import fifteen_minutes, hourly, live_flows
from velib.shared import config, database, logs
from velib.shared.raw_files import GcsObjectStore, ObjectStore

log = structlog.get_logger()

SECOND = datetime.timedelta(seconds=1)
MINUTE = datetime.timedelta(minutes=1)
HOUR = datetime.timedelta(hours=1)
DAY = datetime.timedelta(days=1)

type Job = Callable[[datetime.datetime], Awaitable[None]]


@dataclasses.dataclass(frozen=True)
class Timed:
    """One job, the beats it runs on, and how long a single run may take."""

    name: str
    job: Job
    period: datetime.timedelta
    offset: datetime.timedelta
    run_limit_seconds: float


def timetable(
    settings: config.Settings,
    *,
    clock: Clock,
    store: ObjectStore,
    client: httpx2.AsyncClient,
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> list[Timed]:
    """Every job the collector runs, with its beats.

    Each run limit is shorter than the job's period, so a stuck run is dropped
    before the next beat is due.
    """
    run_log = fetching.RunLog(session_factory, settings.collector_name, clock)

    async def heartbeat(_beat: datetime.datetime) -> None:
        """Show the program isn't frozen: a stuck event loop stops touching the file."""
        # Called straight from the event loop on purpose (one tiny file call): the
        # file must go stale exactly when the loop itself is stuck.
        settings.heartbeat_file.touch()

    return [
        Timed(
            "station_status",
            functools.partial(stations.fetch_status, client=client, store=store, run_log=run_log),
            period=MINUTE,
            offset=0 * SECOND,
            run_limit_seconds=55,
        ),
        Timed(
            "tidy",
            functools.partial(fifteen_minutes.tidy, store=store, session_factory=session_factory),
            period=15 * MINUTE,
            offset=MINUTE,
            run_limit_seconds=600,
        ),
        # A job of its own, not a step of tidy: a failure or a slow catch-up here
        # is dropped by its own run limit and never touches tidy's rows.
        Timed(
            "flows",
            functools.partial(live_flows.keep_up, store=store, session_factory=session_factory),
            period=15 * MINUTE,
            offset=7 * MINUTE,
            run_limit_seconds=600,
        ),
        # Every minute, not once an hour: the job only reads how far the 15-minute
        # tables have got, so an hour is built within a minute of its last flow rows
        # (at 7 past, about 6 seconds on 13 Dec 2026) however late those are. Half a
        # minute off the other jobs' beats, so it finds their rows already saved.
        # The first run on an empty table fills the whole history a slice at a time:
        # a run cut off by its limit keeps the days it finished.
        Timed(
            "hourly",
            functools.partial(hourly.keep_up, session_factory=session_factory),
            period=MINUTE,
            offset=30 * SECOND,
            run_limit_seconds=55,
        ),
        Timed(
            "weather",
            functools.partial(
                weather.fetch_weather,
                client=client,
                store=store,
                run_log=run_log,
                session_factory=session_factory,
            ),
            period=HOUR,
            offset=50 * MINUTE,
            run_limit_seconds=300,
        ),
        Timed(
            "station_information",
            functools.partial(
                stations.fetch_information,
                client=client,
                store=store,
                run_log=run_log,
                session_factory=session_factory,
            ),
            period=DAY,
            offset=5 * MINUTE,
            run_limit_seconds=120,
        ),
        Timed("heartbeat", heartbeat, period=15 * SECOND, offset=0 * SECOND, run_limit_seconds=5),
    ]


# Jobs that also run once at start-up: a new copy fills the station list and
# rebuilds any 15-minute rows and flow rows that are missing, without waiting for
# its beat.
RUN_AT_START = ("station_information", "tidy", "flows")
# After a stop is asked for, jobs in flight get this long to finish. Kubernetes
# kills the pod 60 seconds after its stop signal. A fetch and its save normally
# take a few seconds, so they finish. A long rebuild of rows is cut off: it
# loses nothing, because rows are rebuilt from the raw files on the next run.
SHUTDOWN_SECONDS = 45.0


async def _cut_off_at_stop(stop: asyncio.Event, tasks: list[asyncio.Task[None]]) -> None:
    """Once a stop is asked for, cancel whatever is still running `SHUTDOWN_SECONDS` later."""
    await stop.wait()
    _, still_running = await asyncio.wait(tasks, timeout=SHUTDOWN_SECONDS)
    if still_running:
        log.warning("jobs_cut_off_at_stop", jobs=sorted(task.get_name() for task in still_running))
    for task in still_running:
        task.cancel()


async def run(jobs: list[Timed], *, stop: asyncio.Event, clock: Clock) -> None:
    """Run every job on its beats until `stop` is set, then let jobs in flight finish.

    The start-up runs are tasks of their own, so a slow catch-up or a database
    outage never holds back the minute fetch. A job still running
    `SHUTDOWN_SECONDS` after the stop is cancelled.
    """
    log.info("collector_started", jobs=[timed.name for timed in jobs])
    async with asyncio.TaskGroup() as group:
        tasks: list[asyncio.Task[None]] = []
        for timed in jobs:
            if timed.name in RUN_AT_START:
                tasks.append(
                    group.create_task(
                        run_job(
                            timed.job,
                            name=timed.name,
                            beat=clock.now(),
                            run_limit_seconds=timed.run_limit_seconds,
                        ),
                        name=timed.name,
                    )
                )
            tasks.append(
                group.create_task(
                    run_every(
                        timed.job,
                        name=timed.name,
                        period=timed.period,
                        offset=timed.offset,
                        stop=stop,
                        clock=clock,
                        run_limit_seconds=timed.run_limit_seconds,
                    ),
                    name=timed.name,
                )
            )
        group.create_task(_cut_off_at_stop(stop, tasks))
    log.info("collector_stopped")


def stop_on_signals() -> asyncio.Event:
    """An event that is set when the process is asked to stop.

    Kubernetes sends SIGTERM before it removes a pod; Ctrl-C sends SIGINT.
    """
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signal_number, stop.set)
    return stop


async def serve(settings: config.Settings) -> None:
    """Connect to the real bucket, database and feeds, and run until asked to stop."""
    stop = stop_on_signals()
    clock = SystemClock()
    engine = database.make_engine(settings.database_url)
    try:
        async with fetching.make_http_client() as client:
            jobs = timetable(
                settings,
                clock=clock,
                store=GcsObjectStore(settings.raw_bucket),
                client=client,
                session_factory=database.make_session_factory(engine),
            )
            await run(jobs, stop=stop, clock=clock)
    finally:
        await engine.dispose()


def main() -> None:
    """The `velib-collector` command."""
    settings = config.get_settings()
    logs.configure_logging(settings.log_level)
    asyncio.run(serve(settings))
