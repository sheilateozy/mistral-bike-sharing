"""The nightly plan, end to end: forecast, plan, review. And, the next evening, its scores.

`run_night` runs one plan night from the merged pieces, in this order:

1. Timestral's forecast for the 24 hours from 01:30 Paris, saved.
2. The rules-based baseline forecast for the same clock, saved: the rung every
   other plan is compared with.
3. One plan per station, built on Timestral's forecast; on the baseline's when
   Timestral failed. The plan then points at a `baseline` forecast run, and
   Timestral's run row says `failed`: that is how the tables mark the fallback.
4. The LLM review of each station that waits for one.

`score_night` scores a finished day: the plans (as it was, draft, final, perfect)
and the night's forecast runs. It is a separate step because the real day is
only known in the evening.

No table has a "night" key: every run has a fresh UUID. A night is found by its
plan date, its clock (01:30 Paris), its run kind and its label. Running the same
night again resumes it and writes nothing twice:

- if the night's plans exist, steps 1 to 3 are skipped, and the review only
  takes the stations still `pending` (a station whose review was saved is never
  reviewed again);
- otherwise each forecast that already ended well for the night is reused.

A lock in Postgres stops two runs of the same night at the same time.

As a command, live nights only (the review reads the present, which a replayed
night must not see):

    python -m velib.agent.night run --date 2026-12-15
    python -m velib.agent.night score --date 2026-12-15

`run` belongs a few minutes after 01:30 Paris (01:35 at the earliest, so the
01:30 quarter-hour rows exist), and refuses before then and after 06:00. `score`
refuses before 20:30 Paris. Exit codes: 0 the night is fine, 3 it went out
degraded (planned on the baseline, no baseline, or a station not reviewed), 1 it
failed (no plan published) or was refused.
"""

import argparse
import asyncio
import contextlib
import dataclasses
import datetime
import enum
import hashlib
import importlib.resources
import pathlib
import sys
import tomllib
import traceback
import uuid
from collections.abc import AsyncGenerator, Callable, Sequence
from typing import TYPE_CHECKING, Any, Final

import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib import config, db, logs
from velib.agent import baseline, plan, plan_writer, scoring
from velib.agent.review.plan_review.run import ReviewSummary, review_plan_run
from velib.agent.tables import (
    Forecast,
    ForecastRun,
    ForecastRunStatus,
    Plan,
    Review,
    RunKind,
    Source,
)

if TYPE_CHECKING:
    import numpy.typing

    from velib.agent.review.loop import Clock
    from velib.agent.review.model import ChatModel
    from velib.agent.review.search import SearchBackend
    from velib.agent.review.sql import QueryRunner
    from velib.agent.timestral.forecaster import QuantileForecast, QuantileModel

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

log = structlog.get_logger()

# The nightly plan is made at 01:30 in Paris; the run starts once the 01:30 rows exist.
PLAN_TIME: Final = datetime.time(1, 30)
EARLIEST_START: Final = datetime.time(1, 35)
# The planned day begins at 06:00: a plan made after that serves nobody.
LATEST_START: Final = datetime.time(6, 0)
# The scored day ends at 20:00; its last hourly rows are in by 20:30.
EARLIEST_SCORE: Final = datetime.time(20, 30)
# The default stations, shipped inside the package so the image has them too.
STATIONS_FILE: Final = "night_stations.toml"
# Timestral's name in `forecast_runs.model`, as its store writes it; repeated here
# because the store can't be imported where the forecasting libraries are missing.
TIMESTRAL_MODEL_NAME: Final = "Timestral-209M"
# Exit codes of the command.
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_DEGRADED: Final = 3


class NightStatus(enum.StrEnum):
    """How a night stands, read from the tables after the run.

    `failed`: no plan, or a station whose plan was never published. `degraded`:
    published, but planned on the baseline, without a baseline to compare with,
    or with a station whose draft went out not reviewed.
    """

    OK = "ok"
    DEGRADED = "degraded"
    FAILED = "failed"


class NightRefused(Exception):
    """The night can't be run or scored as asked. Nothing was written."""


class NightBusy(NightRefused):
    """Another process is running the same night right now."""


@dataclasses.dataclass(frozen=True)
class ReviewTools:
    """What the review needs besides the database: the chat model, the LLM's SQL, search, a clock.

    A live night passes the real ones. A later replay caller passes a `QueryRunner`
    fenced to the night's cutoff, a search with `published_before`, and its own
    clock.
    """

    model: ChatModel
    queries: QueryRunner
    search: SearchBackend
    clock: Clock


@dataclasses.dataclass(frozen=True)
class NightResult:
    """What a night run did, and how the night stands in the tables afterwards.

    `forecast_source` is the forecast the plans were built on. The two run ids
    are the night's forecast runs that ended well, None for one that did not.
    `reviews` counts the plans by review state. `resumed` says the plans already
    existed. `problems` names each reason the night is not `ok`. `review` is what
    this call's review did; None when it did not run or raised.
    """

    plan_date: datetime.date
    status: NightStatus
    plan_run_id: uuid.UUID | None
    forecast_source: Source | None
    timestral_run_id: uuid.UUID | None
    baseline_run_id: uuid.UUID | None
    reviews: dict[str, int]
    resumed: bool
    problems: tuple[str, ...]
    review: ReviewSummary | None


@dataclasses.dataclass(frozen=True)
class NightScores:
    """What scoring a night saved: stations scored, and forecast rows scored per source."""

    plan_run_id: uuid.UUID
    stations_scored: int
    forecast_rows: dict[Source, int]


@dataclasses.dataclass(frozen=True)
class _NightKey:
    """What names one night: its date, its clock, its run kind and its label."""

    plan_date: datetime.date
    as_of: datetime.datetime
    run_kind: RunKind
    label: str | None

    def lock_id(self) -> int:
        """A signed 64-bit number for this night's advisory lock."""
        text = f"velib.agent.night|{self.plan_date}|{self.run_kind}|{self.label}"
        return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big", signed=True)


class _LazyForecaster:
    """Timestral, loaded on its first forecast.

    The load then happens inside the forecast step, so a load that fails (no
    weights, no memory) is saved as a failed forecast run like any other failure.
    """

    def __init__(self, load: Callable[[], QuantileModel]) -> None:
        self._load = load
        self._model: QuantileModel | None = None

    def forecast(
        self,
        context: numpy.typing.NDArray[Any],
        prediction_length: int,
        *,
        past_covariates: numpy.typing.NDArray[Any] | None,
        known_covariates: numpy.typing.NDArray[Any] | None,
        symmetric_averaging: bool,
        clip_nonnegative: bool,
    ) -> QuantileForecast:
        """Load the model if it isn't yet, then forecast with it."""
        if self._model is None:
            self._model = self._load()
        return self._model.forecast(
            context,
            prediction_length,
            past_covariates=past_covariates,
            known_covariates=known_covariates,
            symmetric_averaging=symmetric_averaging,
            clip_nonnegative=clip_nonnegative,
        )


def plan_clock(plan_date: datetime.date) -> datetime.datetime:
    """The night's clock: 01:30 in Paris on `plan_date`, in UTC."""
    return datetime.datetime.combine(plan_date, PLAN_TIME, tzinfo=plan.PARIS).astimezone(
        datetime.UTC
    )


def default_stations() -> list[int]:
    """The station ids in `night_stations.toml`, in the file's order."""
    text = importlib.resources.files("velib.agent").joinpath(STATIONS_FILE).read_text("utf-8")
    return [int(station["id"]) for station in tomllib.loads(text)["station"]]


async def run_night(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    *,
    station_ids: Sequence[int],
    plan_date: datetime.date,
    load_forecaster: Callable[[], QuantileModel],
    review: ReviewTools,
    clock: Callable[[], datetime.datetime],
    run_kind: RunKind = RunKind.LIVE,
    label: str | None = None,
) -> NightResult:
    """Forecast, plan and review the night of `plan_date`, or resume it; returns how it stands.

    `engine` is the program's own login. `load_forecaster` is called only if
    Timestral must run. `clock` stamps the baseline run's start and finish.

    Raises `NightBusy` when another process holds the night, and `NightRefused`
    when the night's plans exist for other stations than `station_ids`. A plan
    that can't be built is not raised: the result says `failed`. Other errors
    (the database gone) propagate.
    """
    stations = list(dict.fromkeys(station_ids))
    key = _NightKey(plan_date, plan_clock(plan_date), run_kind, label)
    sessions = db.make_session_factory(engine)
    async with _night_lock(engine, key):
        log.info("night_started", **_key_fields(key), stations=len(stations))
        plan_run_id = await _existing_plan_run(sessions, key, stations)
        resumed = plan_run_id is not None
        if plan_run_id is None:
            plan_run_id = await _forecast_and_plan(sessions, key, stations, load_forecaster, clock)
        summary = None
        if plan_run_id is not None:
            summary = await _review(engine, plan_run_id, review)
        result = await _night_state(sessions, key, plan_run_id, resumed, summary)
    _log_result(result)
    return result


async def score_night(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    *,
    plan_date: datetime.date,
    run_kind: RunKind = RunKind.LIVE,
    label: str | None = None,
    fill: scoring.Fill = scoring.Fill.PER_MINUTE_SERVED,
) -> NightScores:
    """Score the night of `plan_date` once its day has happened: its plans and its forecasts.

    The forecasts scored are the run the plans were built on and the newest run
    of each source that ended well for the night. Scoring saves by upsert, so a
    second call, after a late review for example, rewrites the same rows.
    Raises `NightRefused` if the night has no plans.
    """
    key = _NightKey(plan_date, plan_clock(plan_date), run_kind, label)
    sessions = db.make_session_factory(engine)
    async with sessions() as session:
        plan_runs = await _plan_runs(session, key)
        if len(plan_runs) != 1:
            raise NightRefused(
                f"the night of {plan_date} has no plan run"
                if not plan_runs
                else f"the night of {plan_date} has {len(plan_runs)} plan runs; score one by id"
            )
        [(plan_run_id, _)] = plan_runs.items()
        runs = {
            source: run_id
            for source in Source
            if (run_id := await _ok_forecast_run(session, key, source)) is not None
        }
        planned_on = await session.get_one(
            ForecastRun, await _plan_forecast_run(session, plan_run_id)
        )
        runs[Source(planned_on.source)] = planned_on.forecast_run_id
    forecast_rows = {
        source: await scoring.score_forecasts(sessions, forecast_run_id=run_id)
        for source, run_id in runs.items()
    }
    stations_scored = await scoring.score_plans(sessions, plan_run_id=plan_run_id, fill=fill)
    scores = NightScores(plan_run_id, stations_scored, forecast_rows)
    log.info(
        "night_scored",
        **_key_fields(key),
        plan_run_id=str(plan_run_id),
        stations_scored=stations_scored,
        forecast_rows={str(source): rows for source, rows in forecast_rows.items()},
    )
    return scores


@contextlib.asynccontextmanager
async def _night_lock(
    engine: sqlalchemy.ext.asyncio.AsyncEngine, key: _NightKey
) -> AsyncGenerator[None]:
    """Hold the night's Postgres advisory lock for the whole run, or raise `NightBusy`.

    A session-level lock, because the run spans many transactions. The
    transaction that takes it is committed at once, so the held connection
    never sits idle in a transaction; the lock outlives the commit.
    """
    lock_id = key.lock_id()
    async with engine.connect() as connection:
        taken = await connection.scalar(
            sqlalchemy.select(sqlalchemy.func.pg_try_advisory_lock(lock_id))
        )
        await connection.commit()
        if not taken:
            raise NightBusy(f"another process is running the night of {key.plan_date}")
        try:
            yield
        finally:
            try:
                await connection.scalar(
                    sqlalchemy.select(sqlalchemy.func.pg_advisory_unlock(lock_id))
                )
                await connection.commit()
            except Exception as error:  # noqa: BLE001 - losing the connection already released the lock; the night's own result must still be reported
                _log_failure("night_unlock_failed", error)


def _of_night(model: type[Plan | ForecastRun], key: _NightKey) -> list[Any]:
    """The WHERE terms that pick `model`'s rows of the night."""
    return [
        model.as_of == key.as_of,
        model.run_kind == key.run_kind,
        model.label.is_not_distinct_from(key.label),
    ]


async def _plan_runs(
    session: sqlalchemy.ext.asyncio.AsyncSession, key: _NightKey
) -> dict[uuid.UUID, set[int]]:
    """The night's plan runs, each with its stations."""
    rows = await session.execute(
        sqlalchemy.select(Plan.plan_run_id, Plan.station_id).where(
            Plan.plan_date == key.plan_date, *_of_night(Plan, key)
        )
    )
    runs: dict[uuid.UUID, set[int]] = {}
    for plan_run_id, station_id in rows:
        runs.setdefault(plan_run_id, set()).add(station_id)
    return runs


async def _existing_plan_run(
    sessions: SessionFactory, key: _NightKey, stations: Sequence[int]
) -> uuid.UUID | None:
    """The night's plan run if it has one. Raises `NightRefused` on two, or on other stations."""
    async with sessions() as session:
        runs = await _plan_runs(session, key)
    if not runs:
        return None
    if len(runs) > 1:
        raise NightRefused(
            f"the night of {key.plan_date} already has {len(runs)} plan runs; "
            "it is left for a person to look at"
        )
    [(plan_run_id, planned)] = runs.items()
    if planned != set(stations):
        raise NightRefused(
            f"the night of {key.plan_date} was planned for other stations "
            f"({len(planned)} planned, {len(stations)} asked for)"
        )
    log.info("night_resumed", plan_run_id=str(plan_run_id))
    return plan_run_id


async def _ok_forecast_run(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    key: _NightKey,
    source: Source,
    stations: Sequence[int] = (),
) -> uuid.UUID | None:
    """The newest run of `source` for the night that ended well and covers every one of `stations`."""
    covered = (
        sqlalchemy.select(sqlalchemy.func.count(sqlalchemy.distinct(Forecast.station_id)))
        .where(
            Forecast.forecast_run_id == ForecastRun.forecast_run_id,
            Forecast.station_id.in_(stations),
        )
        .scalar_subquery()
    )
    return await session.scalar(
        sqlalchemy.select(ForecastRun.forecast_run_id)
        .where(
            ForecastRun.source == source,
            ForecastRun.status == ForecastRunStatus.OK,
            *_of_night(ForecastRun, key),
            covered == len(set(stations)),
        )
        .order_by(ForecastRun.started_at.desc())
        .limit(1)
    )


async def _plan_forecast_run(
    session: sqlalchemy.ext.asyncio.AsyncSession, plan_run_id: uuid.UUID
) -> uuid.UUID:
    """The forecast run a plan run was built on."""
    found = await session.execute(
        sqlalchemy.select(Plan.forecast_run_id).where(Plan.plan_run_id == plan_run_id).limit(1)
    )
    return found.scalar_one()


async def _forecast_and_plan(
    sessions: SessionFactory,
    key: _NightKey,
    stations: Sequence[int],
    load_forecaster: Callable[[], QuantileModel],
    clock: Callable[[], datetime.datetime],
) -> uuid.UUID | None:
    """Steps 1 to 3: both forecasts (reused if they exist), then the plans. None if no plan."""
    timestral_run_id = await _timestral(sessions, key, stations, load_forecaster, clock)
    baseline_run_id = await _baseline(sessions, key, stations, clock)
    planned_on = timestral_run_id or baseline_run_id
    if planned_on is None:
        log.error("night_not_planned", **_key_fields(key), reason="no forecast ended well")
        return None
    if timestral_run_id is None:
        log.warning("night_planned_on_baseline", **_key_fields(key))
    try:
        plan_run_id = await plan_writer.write_plans(
            sessions,
            forecast_run_id=planned_on,
            station_ids=stations,
            as_of=key.as_of,
            run_kind=key.run_kind,
            label=key.label,
        )
    except plan_writer.CannotPlan as error:
        # The message names ids and times only, never a connection detail.
        log.error("night_not_planned", **_key_fields(key), reason=str(error))  # noqa: TRY400 - an expected refusal: its message says it all, a traceback adds nothing
        return None
    log.info("night_planned", plan_run_id=str(plan_run_id), forecast_run_id=str(planned_on))
    return plan_run_id


async def _timestral(
    sessions: SessionFactory,
    key: _NightKey,
    stations: Sequence[int],
    load_forecaster: Callable[[], QuantileModel],
    clock: Callable[[], datetime.datetime],
) -> uuid.UUID | None:
    """Timestral's run for the night: reused, or made now. None if it failed."""
    async with sessions() as session:
        found = await _ok_forecast_run(session, key, Source.TIMESTRAL, stations)
    if found is not None:
        log.info("night_forecast_reused", source=Source.TIMESTRAL, forecast_run_id=str(found))
        return found
    try:
        # Imported here: a process without the forecasting libraries (an image
        # built without the `forecast` group) then falls back to the baseline
        # instead of failing to start.
        from velib.agent.timestral import store
    except ImportError as error:
        _log_failure("night_timestral_failed", error)
        await _save_failed_timestral(sessions, key, stations, clock, type(error).__name__)
        return None
    try:
        return await store.forecast_and_save_night(
            sessions,
            _LazyForecaster(load_forecaster),
            stations,
            key.plan_date,
            key.run_kind,
            key.label,
        )
    except Exception as error:  # noqa: BLE001 - any Timestral failure means the night falls back to the baseline; it is logged
        _log_failure("night_timestral_failed", error)
        return None


async def _save_failed_timestral(
    sessions: SessionFactory,
    key: _NightKey,
    stations: Sequence[int],
    clock: Callable[[], datetime.datetime],
    error_type: str,
) -> None:
    """Save a `failed` Timestral run when its code could not even be imported.

    Timestral's own store writes this row for every other failure; here the store
    itself is what failed to load, so the row is written here, with the same model
    name and the error's kind in its settings.
    """
    now = clock()
    async with sessions.begin() as session:
        await db.upsert(
            session,
            ForecastRun,
            [
                {
                    "forecast_run_id": uuid.uuid4(),
                    "source": Source.TIMESTRAL,
                    "model": TIMESTRAL_MODEL_NAME,
                    "settings": {"stations": len(stations), "not_started": error_type},
                    "as_of": key.as_of,
                    "run_kind": key.run_kind,
                    "label": key.label,
                    "started_at": now,
                    "finished_at": now,
                    "status": ForecastRunStatus.FAILED,
                }
            ],
        )


async def _baseline(
    sessions: SessionFactory,
    key: _NightKey,
    stations: Sequence[int],
    clock: Callable[[], datetime.datetime],
) -> uuid.UUID | None:
    """The baseline's run for the night: reused, or made now. None if it failed."""
    async with sessions() as session:
        found = await _ok_forecast_run(session, key, Source.BASELINE, stations)
    if found is not None:
        log.info("night_forecast_reused", source=Source.BASELINE, forecast_run_id=str(found))
        return found
    try:
        return await baseline.write_baseline_forecast(
            sessions,
            station_ids=stations,
            as_of=key.as_of,
            run_kind=key.run_kind,
            label=key.label,
            clock=clock,
        )
    except Exception as error:  # noqa: BLE001 - the baseline is the comparison rung; the night goes on without it, and it is logged
        _log_failure("night_baseline_failed", error)
        return None


async def _review(
    engine: sqlalchemy.ext.asyncio.AsyncEngine, plan_run_id: uuid.UUID, tools: ReviewTools
) -> ReviewSummary | None:
    """Step 4: review every station still pending. None if the review as a whole raised.

    A station whose own review fails is published as not reviewed by
    `review_plan_run` itself. Only a failure around all of them lands here; the
    stations then stay pending, and a re-run reviews them.
    """
    try:
        return await review_plan_run(
            plan_run_id,
            engine=engine,
            model=tools.model,
            queries=tools.queries,
            search=tools.search,
            clock=tools.clock,
        )
    except Exception as error:  # noqa: BLE001 - the night's state is read from the tables next and reported as failed; it is logged
        _log_failure("night_review_failed", error)
        return None


async def _night_state(
    sessions: SessionFactory,
    key: _NightKey,
    plan_run_id: uuid.UUID | None,
    resumed: bool,
    summary: ReviewSummary | None,
) -> NightResult:
    """How the night stands in the tables, so a re-run reports what the first run left."""
    async with sessions() as session:
        timestral_run_id = await _ok_forecast_run(session, key, Source.TIMESTRAL)
        baseline_run_id = await _ok_forecast_run(session, key, Source.BASELINE)
        forecast_source = None
        reviews: dict[str, int] = {}
        if plan_run_id is not None:
            planned_on = await session.get_one(
                ForecastRun, await _plan_forecast_run(session, plan_run_id)
            )
            forecast_source = Source(planned_on.source)
            counted = await session.execute(
                sqlalchemy.select(Plan.review, sqlalchemy.func.count())
                .where(Plan.plan_run_id == plan_run_id)
                .group_by(Plan.review)
            )
            reviews = dict(counted.all())
    problems = []
    if plan_run_id is None:
        problems.append("no_plans")
    if reviews.get(Review.PENDING):
        problems.append("stations_not_published")
    if forecast_source is Source.BASELINE:
        problems.append("planned_on_baseline")
    if baseline_run_id is None:
        problems.append("no_baseline_forecast")
    if reviews.get(Review.NOT_REVIEWED):
        problems.append("stations_not_reviewed")
    failed = {"no_plans", "stations_not_published"}
    status = (
        NightStatus.FAILED
        if failed.intersection(problems)
        else NightStatus.DEGRADED
        if problems
        else NightStatus.OK
    )
    return NightResult(
        plan_date=key.plan_date,
        status=status,
        plan_run_id=plan_run_id,
        forecast_source=forecast_source,
        timestral_run_id=timestral_run_id,
        baseline_run_id=baseline_run_id,
        reviews=reviews,
        resumed=resumed,
        problems=tuple(problems),
        review=summary,
    )


def _key_fields(key: _NightKey) -> dict[str, object]:
    """A night's key as log fields."""
    return {
        "plan_date": str(key.plan_date),
        "as_of": key.as_of.isoformat(),
        "run_kind": str(key.run_kind),
        "label": key.label,
    }


def _log_result(result: NightResult) -> None:
    """One line that says how the night ended: info if ok, warning if degraded, error if failed."""
    fields = {
        "plan_date": str(result.plan_date),
        "status": str(result.status),
        "plan_run_id": str(result.plan_run_id) if result.plan_run_id else None,
        "forecast_source": str(result.forecast_source) if result.forecast_source else None,
        "timestral_run_id": str(result.timestral_run_id) if result.timestral_run_id else None,
        "baseline_run_id": str(result.baseline_run_id) if result.baseline_run_id else None,
        "reviews": result.reviews,
        "resumed": result.resumed,
        "problems": list(result.problems),
        "review_cost_usd": result.review.cost_usd if result.review else None,
    }
    if result.status is NightStatus.FAILED:
        log.error("night_finished", **fields)
    elif result.status is NightStatus.DEGRADED:
        log.warning("night_finished", **fields)
    else:
        log.info("night_finished", **fields)


def _log_failure(event: str, error: BaseException) -> None:
    """Log an error's kind and the code lines it passed through, never its text.

    The text of a database error can hold the database's address.
    """
    frames = traceback.extract_tb(error.__traceback__)
    log.error(
        event,
        error_type=type(error).__name__,
        at=[f"{pathlib.Path(f.filename).name}:{f.lineno} {f.name}" for f in frames[-6:]],
    )


def exit_code(status: NightStatus) -> int:
    """The command's exit code for a night that ended in `status`."""
    return {
        NightStatus.OK: EXIT_OK,
        NightStatus.DEGRADED: EXIT_DEGRADED,
        NightStatus.FAILED: EXIT_FAILED,
    }[status]


def _paris_now() -> datetime.datetime:
    """The wall clock, in Paris."""
    return datetime.datetime.now(plan.PARIS)


def _check_run_window(plan_date: datetime.date, now: datetime.datetime) -> None:
    """Raise `NightRefused` unless `now` is between 01:35 and 06:00 Paris on `plan_date`."""
    earliest = datetime.datetime.combine(plan_date, EARLIEST_START, tzinfo=plan.PARIS)
    latest = datetime.datetime.combine(plan_date, LATEST_START, tzinfo=plan.PARIS)
    if not earliest <= now < latest:
        raise NightRefused(
            f"a live night of {plan_date} runs between {earliest:%Y-%m-%d %H:%M} and "
            f"{latest:%H:%M} Paris; it is {now.astimezone(plan.PARIS):%Y-%m-%d %H:%M}"
        )


def _check_score_window(plan_date: datetime.date, now: datetime.datetime) -> None:
    """Raise `NightRefused` before 20:30 Paris on `plan_date`: the day isn't over yet."""
    earliest = datetime.datetime.combine(plan_date, EARLIEST_SCORE, tzinfo=plan.PARIS)
    if now < earliest:
        raise NightRefused(
            f"the day {plan_date} can be scored from {earliest:%Y-%m-%d %H:%M} Paris"
        )


def _stations(text: str) -> list[int]:
    """A command-line list of station ids, such as `213688169,4294967301`."""
    return [int(station_id) for station_id in text.split(",")]


def _parser() -> argparse.ArgumentParser:
    """The command line: `run` and `score`, each for one date."""
    parser = argparse.ArgumentParser(
        prog="python -m velib.agent.night",
        description="Run or score one live plan night.",
    )
    steps = parser.add_subparsers(dest="step", required=True)
    run_step = steps.add_parser("run", help="forecast, plan and review the night of --date")
    run_step.add_argument("--date", type=datetime.date.fromisoformat, required=True)
    run_step.add_argument(
        "--stations", type=_stations, help="station ids, comma-separated; the ten by default"
    )
    score_step = steps.add_parser("score", help="score the night of --date once its day is over")
    score_step.add_argument("--date", type=datetime.date.fromisoformat, required=True)
    score_step.add_argument(
        "--fill",
        type=scoring.Fill,
        choices=list(scoring.Fill),
        default=scoring.Fill.PER_MINUTE_SERVED,
    )
    return parser


async def _run_live(args: argparse.Namespace) -> int:
    """Run the live night with the real model, search and database; returns the exit code."""
    # Imported here, so `score` needs neither the review's settings nor its clients.
    from velib.agent.review import model, search, sql
    from velib.agent.review.config import get_review_settings

    def load_forecaster() -> QuantileModel:
        """Timestral's real weights."""
        from velib.agent.timestral import forecaster

        return forecaster.load_model()

    _check_run_window(args.date, _paris_now())
    # Read every setting before anything is written: a missing one stops here.
    settings = get_review_settings()
    engine = db.make_engine(config.DatabaseSettings().database_url)
    query_engine = sql.make_query_engine(settings.llm_database_url.get_secret_value())
    exa = search.make_exa_client(settings.exa_api_key)
    try:
        result = await run_night(
            engine,
            station_ids=args.stations or default_stations(),
            plan_date=args.date,
            load_forecaster=load_forecaster,
            review=ReviewTools(
                model=model.MistralChatModel(model.make_mistral_client(settings.mistral_api_key)),
                # A live night reads the present: the hourly tables and the agent's own.
                queries=sql.QueryRunner(query_engine, ("public", "agent")),
                search=search.ExaSearch(exa),
                clock=lambda: datetime.datetime.now(datetime.UTC),
            ),
            clock=lambda: datetime.datetime.now(datetime.UTC),
        )
    finally:
        await exa.aclose()
        await query_engine.dispose()
        await engine.dispose()
    return exit_code(result.status)


async def _score_live(args: argparse.Namespace) -> int:
    """Score the live night; returns the exit code."""
    _check_score_window(args.date, _paris_now())
    engine = db.make_engine(config.DatabaseSettings().database_url)
    try:
        await score_night(engine, plan_date=args.date, fill=args.fill)
    finally:
        await engine.dispose()
    return EXIT_OK


async def _main(args: argparse.Namespace) -> int:
    """Run the chosen step; a refusal or an error is logged and exits 1."""
    try:
        return await (_run_live(args) if args.step == "run" else _score_live(args))
    except NightRefused as refused:
        log.error(  # noqa: TRY400 - an expected refusal: its message says it all, a traceback adds nothing
            "night_refused", step=args.step, plan_date=str(args.date), reason=str(refused)
        )
    except Exception as error:  # noqa: BLE001 - the command must log the failure and exit 1, never print a traceback that can hold a database address
        _log_failure(f"night_{args.step}_crashed", error)
    return EXIT_FAILED


def main() -> None:
    """Parse the command line, run the step, and exit with its code."""
    args = _parser().parse_args()
    logs.configure_logging("INFO")
    sys.exit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
