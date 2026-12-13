"""The whole plan night on a tiny database: what it writes, what a re-run writes, and the fallback."""

import datetime
from collections.abc import AsyncIterator

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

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


async def seed(session_factory: SessionFactory) -> None:
    """A Monday at one station, the Friday before it, and its counts at 01:30 and 06:00."""
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    friday = [station_hour(STATION, hour_end - THREE_DAYS) for hour_end in HOURS]
    monday = [station_hour(STATION, hour_end) for hour_end in HOURS]
    friday[0]["pickups"] = 6
    monday[0]["pickups"] = 8
    await save(session_factory, StationHour, friday + monday)
    await save(
        session_factory,
        StationStatus,
        [
            station_status(STATION, AS_OF, bikes=2, docks=8),
            station_status(STATION, HOURS[0] - HOUR, bikes=3, docks=7),
        ],
    )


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
    engine: sqlalchemy.ext.asyncio.AsyncEngine, loader: Loader, tools: night.ReviewTools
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
