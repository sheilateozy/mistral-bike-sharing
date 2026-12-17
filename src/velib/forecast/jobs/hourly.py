"""The live hourly forecast: one Timestral run per clock hour, for the development ten.

A Kubernetes CronJob starts this command at 8 minutes past every hour (UTC). The
clock `t` is the hour that has just ended. The command:

1. Does nothing if the run for `t` is already saved, as done or as missed. So a
   retry or a second start never writes an hour twice, and a missed hour is
   never filled in later.
2. Waits for the `station_hourly` row ending at `t` of each of the ten stations,
   checking every 15 seconds. The collector builds that hour at about 7.5
   minutes past. If some rows are still missing at 20 past, it forecasts the
   stations that have theirs and lists the others in the run's settings; if
   none has its row, the hour is saved as missed.
3. Asks Timestral for the next 3 hours of bikes available, pick-ups and returns,
   at all 21 levels, from every hourly row up to `t`. It saves one live run row
   and its 1,890 forecast rows in one transaction.

The job stops itself at 35 past and saves the hour as missed if the forecast is
still running then; Kubernetes stops the pod at 36 past whatever happens. An
hour whose every try crashed has no run row at all: that also counts as missed.

`--replay LABEL` forecasts past hours again, `--clock` to `--last-clock`, with the same
code and the same ask, for development runs of the agent. Each is saved as a replay run
under that label, with its true start time: never as a live one. A replay looks for the
hour's rows once and gets 35 minutes from its own start; a missed one saves nothing.
An hour that has a finished forecast already, under any label, is not forecast again.

Usage:
    python -m velib.forecast.jobs.hourly --commit SHA [--clock 2026-12-15T14:00Z]
    python -m velib.forecast.jobs.hourly --commit SHA --replay LABEL \\
        --clock 2026-12-07T19:00Z [--last-clock 2026-12-08T22:00Z]
"""

import argparse
import asyncio
import datetime
import os
import threading
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio
import structlog

from velib.agent import tables
from velib.forecast.jobs import backfill, load_backfill
from velib.forecast.model import timestral, timestral_inputs
from velib.forecast.saving import rows_to_save, saved
from velib.shared import database, logs
from velib.shared.database_tables import StationHour

log = structlog.get_logger()

# The Kubernetes Secret that holds the `agent` login's password (key `password`),
# made by scripts/logins/agent_db_secret.sh. The CronJob names it; a test checks they agree.
SECRET_NAME: Final = "velib-db-agent"  # noqa: S105 - the name of a secret, not its value
# The label of every live hourly run. Its run ids differ from every replay label's.
LABEL: Final = "hourly"
# Saved and asked for: steps 1 to 3. A 3-hour ask was measured as accurate as the
# first 3 hours of a 24-hour ask (the back-fill used the 24-hour one).
STEPS: Final = backfill.STEPS
ASKED_STEPS: Final = 3
POLL_S: Final = 15
# Counted from the clock: when to stop waiting for the hour's rows, and when the
# job stops itself (Kubernetes stops the pod at 36 past).
GIVE_UP_AFTER: Final = datetime.timedelta(minutes=20)
STOP_AFTER: Final = datetime.timedelta(minutes=35)
STATEMENT_TIMEOUT_MS: Final = 60_000

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def clock_at(now: datetime.datetime) -> datetime.datetime:
    """The clock of a run started at `now`: the last whole hour, in UTC."""
    return now.astimezone(datetime.UTC).replace(minute=0, second=0, microsecond=0)


def run_id(clock: datetime.datetime) -> uuid.UUID:
    """The live run's id for one clock: the same on every try."""
    return load_backfill.run_id(LABEL, clock)


def clocks(
    first: datetime.datetime | None,
    last: datetime.datetime | None,
    replay: str | None,
    now: datetime.datetime,
) -> list[datetime.datetime]:
    """The hours a command line asks for, oldest first; raises ValueError for ones it can't have."""
    current = clock_at(now)
    if replay is None:
        if last is not None:
            raise ValueError("several hours need --replay LABEL: the live job runs one")
        return [first or current]
    if replay == LABEL:
        raise ValueError(f"the label {LABEL} is the live runs' own")
    if first is None:
        raise ValueError("a replay needs --clock")
    last = last or first
    if not first <= last <= current:
        raise ValueError("a replay's hours run forwards and have all ended")
    return saved.hours_between(first, last)


def stations() -> list[int]:
    """The development ten: the first 5 full and first 5 empty day stations."""
    return backfill.day_stations()[: backfill.DEVELOPMENT_SET]


def engine(url: str) -> sqlalchemy.ext.asyncio.AsyncEngine:
    """One connection, every statement time-limited, times in UTC."""
    return sqlalchemy.ext.asyncio.create_async_engine(
        url,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c TimeZone=UTC"},
    )


def settings(station_count: int, commit: str) -> dict[str, Any]:
    """What it takes to run a forecast again the same way; saved in `forecast_runs.settings`."""
    return {
        "model_repo": timestral.MODEL_REPO,
        "model_revision": timestral.MODEL_REVISION,
        "levels": [str(level) for level in tables.KNOTS],
        "symmetric_averaging": timestral.SYMMETRIC_AVERAGING,
        "covariate_groups": sorted(timestral.DEFAULT_GROUPS),
        "stations": station_count,
        # The stations left out because their hour hadn't come by the end of the wait.
        "missing_stations": [],
        "steps": STEPS,
        "asked_steps": ASKED_STEPS,
        "repo_commit": commit,
    }


async def _already_saved(session_factory: SessionFactory, run: uuid.UUID) -> bool:
    """Whether the run `run` has a row, done or missed."""
    async with session_factory() as session:
        found = await session.scalar(
            sqlalchemy.select(tables.ForecastRun.forecast_run_id).where(
                tables.ForecastRun.forecast_run_id == run
            )
        )
    return found is not None


async def _rows_in(
    session_factory: SessionFactory, station_ids: Sequence[int], clock: datetime.datetime
) -> set[int]:
    """Which of the stations have their `station_hourly` row ending at `clock`."""
    async with session_factory() as session:
        return set(
            await session.scalars(
                sqlalchemy.select(StationHour.station_id).where(
                    StationHour.station_id.in_(station_ids), StationHour.ts == clock
                )
            )
        )


async def _insert_run(session: sqlalchemy.ext.asyncio.AsyncSession, values: dict[str, Any]) -> bool:
    """Insert the run row unless its clock already has one; returns whether it did.

    A row already there, done or missed, is never changed: an hour is written once.
    """
    inserted = await session.scalar(
        sqlalchemy.dialects.postgresql.insert(tables.ForecastRun)
        .values(values)
        .on_conflict_do_nothing(index_elements=["forecast_run_id"])
        .returning(tables.ForecastRun.forecast_run_id)
    )
    return inserted is not None


def _in_daemon_thread[T](work: Callable[[], T]) -> Awaitable[T]:
    """Run `work` on a daemon thread: one still running at exit doesn't hold the process."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()

    def fail(error: BaseException) -> None:
        if not done.done():
            done.set_exception(error)

    def finish(result: T) -> None:
        if not done.done():
            done.set_result(result)

    def target() -> None:
        try:
            result = work()
        except BaseException as error:  # noqa: BLE001 - handed to the waiting task
            loop.call_soon_threadsafe(fail, error)
        else:
            loop.call_soon_threadsafe(finish, result)

    threading.Thread(target=target, daemon=True).start()
    return done


async def _wait_for_rows(
    session_factory: SessionFactory,
    station_ids: Sequence[int],
    clock: datetime.datetime,
    now: Callable[[], datetime.datetime],
    sleep: Callable[[float], Awaitable[None]],
) -> set[int]:
    """The stations whose hour ending at `clock` came by the end of the wait."""
    while len(found := await _rows_in(session_factory, station_ids, clock)) < len(station_ids):
        if now() >= clock + GIVE_UP_AFTER:
            break
        await sleep(POLL_S)
    return found


async def _save_once(
    session_factory: SessionFactory,
    run: dict[str, Any],
    rows: Sequence[dict[str, Any]] = (),
) -> bool:
    """Save the run row and its forecast rows in one transaction; returns whether it did.

    If another try saved this clock meanwhile, done or missed, its row is kept and
    nothing is written: an hour is written once.
    """
    async with session_factory.begin() as session:
        if not await _insert_run(session, run):
            log.info("hour_saved_meanwhile", clock=run["as_of"].isoformat())
            return False
        if rows:
            await database.upsert(session, tables.Forecast, rows)
    return True


def _stop_at(
    clock: datetime.datetime, run_kind: tables.RunKind, started: datetime.datetime
) -> datetime.datetime:
    """When the run stops itself: 35 past the hour live, and as long after its start in a replay."""
    return STOP_AFTER + (clock if run_kind == tables.RunKind.LIVE else started)


async def run_hour(
    session_factory: SessionFactory,
    model: timestral.QuantileModel,
    clock: datetime.datetime,
    station_ids: Sequence[int],
    *,
    commit: str,
    now: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.UTC),
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    replay: str | None = None,
) -> str:
    """Forecast and save the hour `clock`; returns `saved`, `already_there` or `missed`.

    With `replay`, a past hour is saved as a replay run under that label: no wait for
    its rows, 35 minutes from its own start, and nothing saved when it is missed.
    """
    label = LABEL if replay is None else replay
    run_kind = tables.RunKind.LIVE if replay is None else tables.RunKind.REPLAY
    run = load_backfill.run_id(label, clock)
    if await _already_saved(session_factory, run):
        log.info("hour_already_saved", clock=clock.isoformat())
        return "already_there"
    row: dict[str, Any] = {
        "forecast_run_id": run,
        "source": tables.Source.TIMESTRAL,
        "model": rows_to_save.MODEL_NAME,
        "settings": settings(len(station_ids), commit),
        "as_of": clock,
        "run_kind": run_kind,
        "label": label,
        "started_at": now(),
    }

    async def missed(reason: str, **details: object) -> str:
        if run_kind == tables.RunKind.REPLAY:
            log.warning("replayed_hour_missed", clock=clock.isoformat(), reason=reason, **details)
            return "missed"
        failed = {
            **row,
            "settings": {**row["settings"], "missed": reason, **details},
            "finished_at": now(),
            "status": tables.ForecastRunStatus.FAILED,
        }
        if not await _save_once(session_factory, failed):
            return "already_there"
        log.warning("hour_missed", clock=clock.isoformat(), reason=reason, **details)
        return "missed"

    stop_at = _stop_at(clock, run_kind, now())
    # A replay is long past the wait's end, so it looks once.
    found = await _wait_for_rows(session_factory, station_ids, clock, now, sleep)
    if not found:
        return await missed("no_hourly_rows", hourly_rows_found=0)
    if now() >= stop_at:
        return await missed("timeout")
    # Past the wait: forecast the stations that have their row, list the rest.
    ready = [station for station in station_ids if station in found]
    row["settings"] |= {
        "stations": len(ready),
        "missing_stations": [station for station in station_ids if station not in found],
    }
    if len(ready) < len(station_ids):
        log.warning("stations_without_their_hour", missing=row["settings"]["missing_stations"])

    async with session_factory() as session:
        built = await timestral_inputs.build_inputs(
            session, ready, clock, horizon_hours=ASKED_STEPS
        )
    try:
        result = await asyncio.wait_for(
            _in_daemon_thread(
                lambda: timestral.forecast(
                    model, built, levels=backfill.KNOTS, targets=backfill.TARGETS
                )
            ),
            timeout=max((stop_at - now()).total_seconds(), 0.0),
        )
    except TimeoutError:
        return await missed("timeout")
    rows = rows_to_save.forecast_rows(run, result, run_kind, levels=tables.KNOTS)
    done = {**row, "finished_at": now(), "status": tables.ForecastRunStatus.OK}
    if not await _save_once(session_factory, done, rows):
        return "already_there"
    log.info("hour_saved", clock=clock.isoformat(), rows=len(rows))
    return "saved"


def _clock(text: str) -> datetime.datetime:
    """A whole UTC hour from the command line."""
    value = datetime.datetime.fromisoformat(text).astimezone(datetime.UTC)
    if value != clock_at(value):
        raise argparse.ArgumentTypeError("the clock must be a whole hour")
    return value


async def _main(arguments: argparse.Namespace, hours: Sequence[datetime.datetime]) -> int:
    """Run the hours, one after the other; 1 when a replayed hour had no rows.

    A replay leaves out the hours whose forecast is saved already, whoever made it.
    """
    url = os.environ.get(arguments.database_url_env, "")
    if not url:
        log.error("no_database_url", variable=arguments.database_url_env)
        return 2
    missed = False
    hour_engine = engine(url)
    try:
        if arguments.replay is not None:
            asked = len(hours)
            hours = await saved.missing_hours(database.make_session_factory(hour_engine), hours)
            log.info("hours_to_forecast", asked=asked, missing=len(hours))
            if not hours:
                return 0
        model = await asyncio.to_thread(timestral.load_model)
        for clock in hours:
            outcome = await run_hour(
                database.make_session_factory(hour_engine),
                model,
                clock,
                stations(),
                commit=arguments.commit,
                replay=arguments.replay,
            )
            log.info("forecast_hour_finished", clock=clock.isoformat(), outcome=outcome)
            missed |= outcome == "missed"
    finally:
        await hour_engine.dispose()
    # A missed live hour is saved as missed and must not be retried.
    return 1 if missed and arguments.replay is not None else 0


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--database-url-env",
        default="DATABASE_URL",
        help="the environment variable that holds the database URL (never printed)",
    )
    parser.add_argument("--commit", required=True, help="the repo commit, saved with each run")
    parser.add_argument("--clock", type=_clock, help="the hour to forecast, UTC; default: the last")
    parser.add_argument("--replay", metavar="LABEL", help="forecast past hours as this replay set")
    parser.add_argument("--last-clock", type=_clock, help="with --replay: the last hour, included")
    arguments = parser.parse_args(argv)
    logs.configure_logging("INFO")
    now = datetime.datetime.now(datetime.UTC)
    try:
        hours = clocks(arguments.clock, arguments.last_clock, arguments.replay, now)
    except ValueError as refused:
        parser.error(str(refused))
    return asyncio.run(_main(arguments, hours))


if __name__ == "__main__":
    raise SystemExit(main())
