"""The whole plan night on a tiny database: what it writes, what a re-run writes, and the fallback."""

import asyncio
import datetime
import sys
import uuid
from collections.abc import AsyncIterator

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

import velib.agent.timestral
from tests.agent_rows import (
    HOUR,
    SessionFactory,
    save,
    save_calendar,
    station_hour,
    station_status,
    stepping_clock,
    utc,
)
from tests.review.fakes import ListedSearch, ScriptedModel
from tests.test_timestral_forecaster import FakeModel
from velib.agent import baseline, night, plan, plan_writer
from velib.agent.review import sql
from velib.agent.tables import (
    AgentRun,
    ForecastRun,
    ForecastScore,
    Plan,
    PlanCurve,
    PlanScore,
    Review,
    RunKind,
    Source,
)
from velib.agent.timestral import store
from velib.agent.timestral.forecaster import QuantileModel
from velib.models import StationHour, StationStatus

STATION = 213688169
MONDAY = datetime.date(2026, 12, 7)
HOURS = plan.plan_hour_ends(MONDAY)
# 01:30 in Paris on that Monday.
AS_OF = utc(12, 7, 0, 30)
THREE_DAYS = datetime.timedelta(days=3)
WRITTEN = (ForecastRun, Plan, PlanCurve, AgentRun)


class Loader:
    """Stands in for loading Timestral's weights: counts its calls, and fails like missing weights."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> QuantileModel:
        """Count the call, then fail."""
        self.calls += 1
        raise RuntimeError("no weights here")


class GoodLoader:
    """Stands in for loading Timestral's weights: counts its calls, and gives a fake model."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> QuantileModel:
        """Count the call, then give the fake model."""
        self.calls += 1
        return FakeModel()


async def seed(session_factory: SessionFactory, *, count_at_0130: bool = True) -> None:
    """A Monday at one station, the Friday before it, and its counts at 01:30 and 06:00."""
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    friday = [station_hour(STATION, hour_end - THREE_DAYS) for hour_end in HOURS]
    monday = [station_hour(STATION, hour_end) for hour_end in HOURS]
    friday[0]["pickups"] = 6
    monday[0]["pickups"] = 8
    await save(session_factory, StationHour, friday + monday)
    statuses = [station_status(STATION, HOURS[0] - HOUR, bikes=3, docks=7)]
    if count_at_0130:
        statuses.append(station_status(STATION, AS_OF, bikes=2, docks=8))
    await save(session_factory, StationStatus, statuses)


@pytest.fixture
async def tools(database_url: str) -> AsyncIterator[night.ReviewTools]:
    """Review tools whose model and search are fakes that would fail the test if they answered."""
    query_engine = sql.make_query_engine(database_url)
    yield night.ReviewTools(
        model=ScriptedModel(RuntimeError("the model was called")),
        queries=sql.QueryRunner(query_engine, ("public", "agent")),
        search=ListedSearch(),
        clock=stepping_clock(utc(12, 7, 0, 36)),
    )
    await query_engine.dispose()


async def run(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    loader: Loader | GoodLoader,
    tools: night.ReviewTools,
) -> night.NightResult:
    """Run the Monday's night for the one station."""
    return await night.run_night(
        engine,
        station_ids=(STATION,),
        plan_date=MONDAY,
        load_forecaster=loader,
        review=tools,
        clock=stepping_clock(utc(12, 7, 0, 35)),
    )


async def counts(session_factory: SessionFactory) -> dict[str, int]:
    """How many rows each table the night writes holds."""
    async with session_factory() as session:
        return {
            model.__tablename__: await session.scalar(
                sqlalchemy.select(sqlalchemy.func.count()).select_from(model)
            )
            or 0
            for model in WRITTEN
        }


async def test_when_timestral_fails_the_night_is_planned_on_the_baseline_and_says_so(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    await seed(session_factory)

    result = await run(engine, Loader(), tools)

    async with session_factory() as session:
        runs = {run.source: run for run in await session.scalars(sqlalchemy.select(ForecastRun))}
        saved = (await session.scalars(sqlalchemy.select(Plan))).one()
    assert {source: run.status for source, run in runs.items()} == {
        Source.TIMESTRAL: "failed",
        Source.BASELINE: "ok",
    }
    assert saved.forecast_run_id == runs[Source.BASELINE].forecast_run_id
    assert (saved.as_of, saved.run_kind) == (AS_OF, RunKind.LIVE)
    # The review was asked for, and published the draft even though it could not run.
    assert saved.review != Review.PENDING
    assert saved.published_at is not None
    assert result.status is night.NightStatus.DEGRADED
    assert result.forecast_source is Source.BASELINE
    assert result.plan_run_id == saved.plan_run_id
    assert result.timestral_run_id is None
    assert "planned_on_baseline" in result.problems


async def test_a_second_run_of_the_same_night_writes_nothing_and_calls_nothing(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    await seed(session_factory)
    first = await run(engine, Loader(), tools)
    before = await counts(session_factory)

    loader = Loader()
    second = await run(engine, loader, tools)

    assert await counts(session_factory) == before
    assert loader.calls == 0
    assert second.resumed
    assert second.plan_run_id == first.plan_run_id
    assert second.review is not None
    assert (second.review.kept, second.review.changed, second.review.not_reviewed) == (0, 0, 0)


async def test_a_night_that_stopped_after_its_plans_is_reviewed_not_planned_again(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    await seed(session_factory)
    forecast_run_id = await baseline.write_baseline_forecast(
        session_factory,
        station_ids=(STATION,),
        as_of=AS_OF,
        run_kind=RunKind.LIVE,
        label=None,
        clock=stepping_clock(utc(12, 7, 0, 35)),
    )
    plan_run_id = await plan_writer.write_plans(
        session_factory,
        forecast_run_id=forecast_run_id,
        station_ids=(STATION,),
        as_of=AS_OF,
        run_kind=RunKind.LIVE,
        label=None,
    )

    loader = Loader()
    result = await run(engine, loader, tools)

    async with session_factory() as session:
        runs = (await session.scalars(sqlalchemy.select(ForecastRun))).all()
        saved = (await session.scalars(sqlalchemy.select(Plan))).one()
    assert loader.calls == 0
    assert [run.forecast_run_id for run in runs] == [forecast_run_id]
    assert result.resumed
    assert result.plan_run_id == plan_run_id
    assert saved.review != Review.PENDING


async def test_a_night_for_other_stations_than_its_plans_is_refused(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    await seed(session_factory)
    await run(engine, Loader(), tools)
    before = await counts(session_factory)

    with pytest.raises(night.NightRefused, match="stations"):
        await night.run_night(
            engine,
            station_ids=(STATION, 4294967301),
            plan_date=MONDAY,
            load_forecaster=Loader(),
            review=tools,
            clock=stepping_clock(utc(12, 7, 0, 35)),
        )
    assert await counts(session_factory) == before


async def test_scoring_a_night_scores_its_plans_and_its_forecasts(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    await seed(session_factory)
    result = await run(engine, Loader(), tools)

    scores = await night.score_night(engine, plan_date=MONDAY)

    async with session_factory() as session:
        whiches = set(await session.scalars(sqlalchemy.select(PlanScore.which)))
        scored_runs = set(await session.scalars(sqlalchemy.select(ForecastScore.forecast_run_id)))
    assert scores.plan_run_id == result.plan_run_id
    assert scores.stations_scored == 1
    assert whiches == {"as_it_was", "draft", "final", "perfect"}
    assert scored_runs == {result.baseline_run_id}
    # 14 hours of pickups and of returns happened.
    assert scores.forecast_rows == {Source.BASELINE: 28}


async def test_scoring_a_night_that_was_never_planned_is_refused(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    with pytest.raises(night.NightRefused, match="no plan"):
        await night.score_night(engine, plan_date=MONDAY)


async def test_when_timestral_works_the_night_is_planned_on_its_forecast(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    await seed(session_factory)
    loader = GoodLoader()

    result = await run(engine, loader, tools)

    async with session_factory() as session:
        runs = {run.source: run for run in await session.scalars(sqlalchemy.select(ForecastRun))}
        saved = (await session.scalars(sqlalchemy.select(Plan))).one()
    assert loader.calls == 1
    assert {source: run.status for source, run in runs.items()} == {
        Source.TIMESTRAL: "ok",
        Source.BASELINE: "ok",
    }
    assert saved.forecast_run_id == runs[Source.TIMESTRAL].forecast_run_id
    assert result.forecast_source is Source.TIMESTRAL
    assert result.timestral_run_id == runs[Source.TIMESTRAL].forecast_run_id
    # The tiny database has no brief facts, so the review publishes the draft unreviewed.
    assert result.problems == ("stations_not_reviewed",)


async def test_without_the_forecasting_libraries_a_failed_timestral_run_is_still_saved(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed(session_factory)
    # None in sys.modules makes the import raise ImportError, as with no numpy installed.
    monkeypatch.setitem(sys.modules, "velib.agent.timestral.store", None)
    monkeypatch.delattr(velib.agent.timestral, "store")

    result = await run(engine, GoodLoader(), tools)

    async with session_factory() as session:
        failed = (
            await session.scalars(
                sqlalchemy.select(ForecastRun).where(ForecastRun.source == Source.TIMESTRAL)
            )
        ).one()
    assert (failed.status, failed.model, failed.as_of) == ("failed", store.MODEL_NAME, AS_OF)
    assert result.forecast_source is Source.BASELINE


async def test_a_night_that_could_not_plan_reuses_its_forecasts_when_run_again(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    # No count at 01:30 yet: the plans can't be built.
    await seed(session_factory, count_at_0130=False)
    first = await run(engine, Loader(), tools)
    await save(session_factory, StationStatus, [station_status(STATION, AS_OF, bikes=2, docks=8)])

    second = await run(engine, Loader(), tools)

    async with session_factory() as session:
        baselines = (
            await session.scalars(
                sqlalchemy.select(ForecastRun).where(ForecastRun.source == Source.BASELINE)
            )
        ).all()
        plans = (await session.scalars(sqlalchemy.select(Plan))).all()
    assert (first.status, first.problems[0]) == (night.NightStatus.FAILED, "no_plans")
    assert len(baselines) == 1
    assert len(plans) == 1
    assert second.plan_run_id == plans[0].plan_run_id


async def test_two_runs_of_the_same_night_at_once_plan_it_once(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    tools: night.ReviewTools,
) -> None:
    await seed(session_factory)

    results = await asyncio.gather(
        run(engine, Loader(), tools), run(engine, Loader(), tools), return_exceptions=True
    )

    async with session_factory() as session:
        plans = (await session.scalars(sqlalchemy.select(Plan))).all()
    assert sorted(type(result).__name__ for result in results) == ["NightBusy", "NightResult"]
    assert len(plans) == 1


PARIS = plan.PARIS


@pytest.mark.parametrize(
    ("hour", "minute", "allowed"),
    [(1, 34, False), (1, 35, True), (5, 59, True), (6, 0, False)],
)
def test_a_live_night_runs_only_between_0135_and_0600_paris(
    hour: int, minute: int, allowed: bool
) -> None:
    now = datetime.datetime(2026, 12, 7, hour, minute, tzinfo=PARIS)
    if allowed:
        night._check_run_window(MONDAY, now)
    else:
        with pytest.raises(night.NightRefused):
            night._check_run_window(MONDAY, now)


def test_a_day_is_scored_from_2030_paris() -> None:
    with pytest.raises(night.NightRefused):
        night._check_score_window(MONDAY, datetime.datetime(2026, 12, 7, 20, 29, tzinfo=PARIS))
    night._check_score_window(MONDAY, datetime.datetime(2026, 12, 7, 20, 30, tzinfo=PARIS))


def test_only_a_fine_night_exits_zero() -> None:
    assert night.exit_code(night.NightStatus.OK) == 0
    assert night.exit_code(night.NightStatus.DEGRADED) == 3
    assert night.exit_code(night.NightStatus.FAILED) == 1


def _timestral_run(number: int, kind: RunKind, label: str | None, started_days: int) -> dict:
    """A finished Timestral run at the Monday's clock, started `started_days` after it."""
    started = AS_OF + datetime.timedelta(days=started_days, minutes=5)
    return {
        "forecast_run_id": uuid.UUID(int=number),
        "source": Source.TIMESTRAL,
        "model": "timestral",
        "settings": {},
        "as_of": AS_OF,
        "run_kind": kind,
        "label": label,
        "started_at": started,
        "finished_at": started + datetime.timedelta(minutes=1),
        "status": "ok",
    }


@pytest.mark.parametrize(
    "replay_label",
    [
        "backfill-nov",
        # No CHECK ties a forecast run's label to its kind, so a replay may have none:
        # then only the run-kind filter keeps it out.
        None,
    ],
)
async def test_a_live_night_never_takes_an_ok_replay_run_made_at_its_clock(
    session_factory: SessionFactory, replay_label: str | None
) -> None:
    # The live database holds back-filled replay runs beside the live ones. A replay at the
    # same clock that started later is still never the live night's forecast.
    live = _timestral_run(1, RunKind.LIVE, None, started_days=0)
    replay = _timestral_run(2, RunKind.REPLAY, replay_label, started_days=4)
    await save(session_factory, ForecastRun, [live, replay])
    key = night._NightKey(MONDAY, AS_OF, RunKind.LIVE, None)

    async with session_factory() as session:
        assert (
            await night._ok_forecast_run(session, key, Source.TIMESTRAL) == live["forecast_run_id"]
        )
        await session.execute(
            sqlalchemy.delete(ForecastRun).where(
                ForecastRun.forecast_run_id == live["forecast_run_id"]
            )
        )
        assert await night._ok_forecast_run(session, key, Source.TIMESTRAL) is None


async def test_a_replay_night_takes_only_its_own_set_s_run(session_factory: SessionFactory) -> None:
    # Two replay sets at one clock: each night reads its own label's run, never the other's.
    november = _timestral_run(1, RunKind.REPLAY, "backfill-nov", started_days=0)
    december = _timestral_run(2, RunKind.REPLAY, "backfill-dec", started_days=4)
    await save(session_factory, ForecastRun, [november, december])
    key = night._NightKey(MONDAY, AS_OF, RunKind.REPLAY, "backfill-nov")

    async with session_factory() as session:
        found = await night._ok_forecast_run(session, key, Source.TIMESTRAL)
        assert found == november["forecast_run_id"]
        await session.execute(
            sqlalchemy.delete(ForecastRun).where(
                ForecastRun.forecast_run_id == november["forecast_run_id"]
            )
        )
        assert await night._ok_forecast_run(session, key, Source.TIMESTRAL) is None
