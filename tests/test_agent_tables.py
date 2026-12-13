"""The agent's tables: the migration builds schema `agent`, rows read back whole, bad values are refused."""

import datetime
import decimal
import io
import uuid
from collections.abc import Sequence
from typing import Any

import alembic.command
import alembic.config
import alembic.script
import pytest
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio

from tests.conftest import alembic_config
from velib import db
from velib.agent import tables
from velib.agent.tables import (
    AgentRun,
    Forecast,
    ForecastRun,
    ForecastScore,
    Plan,
    PlanCurve,
    PlanScore,
    ToolCall,
)
from velib.models import Base

UTC = datetime.UTC
AGENT_REVISION = "8a3eed4069b1"
AS_OF = datetime.datetime(2026, 12, 12, 0, 30, tzinfo=UTC)
STATION = 213688169

# The contract the forecaster and the review code are written against.
COLUMNS = {
    "forecast_runs": [
        "forecast_run_id",
        "source",
        "model",
        "settings",
        "as_of",
        "run_kind",
        "label",
        "started_at",
        "finished_at",
        "status",
    ],
    "forecasts": [
        "forecast_run_id",
        "source",
        "as_of",
        "run_kind",
        "station_id",
        "target",
        "target_ts",
        "hours_ahead",
        "level",
        "value",
    ],
    "forecast_scores": [
        "forecast_run_id",
        "source",
        "as_of",
        "run_kind",
        "station_id",
        "target",
        "target_ts",
        "hours_ahead",
        "actual",
        "middle",
        "error",
    ],
    "plans": [
        "plan_run_id",
        "station_id",
        "run_kind",
        "label",
        "as_of",
        "plan_date",
        "forecast_run_id",
        "docks",
        "count_at_0130",
        "station_state",
        "target",
        "good_low",
        "good_high",
        "turned_away_at_count",
        "turned_away_at_target",
        "anchor_drain_more",
        "anchor_fill_more",
        "draft_move",
        "draft_rule",
        "review",
        "final_move",
        "reason",
        "agent_run_id",
        "published_at",
    ],
    "plan_curves": [
        "plan_run_id",
        "station_id",
        "start_count",
        "turned_away",
        "no_bike",
        "no_dock",
    ],
    "plan_scores": [
        "plan_run_id",
        "station_id",
        "plan_date",
        "which",
        "start_count",
        "turned_away",
        "no_bike",
        "no_dock",
    ],
    "agent_runs": [
        "agent_run_id",
        "plan_run_id",
        "station_id",
        "run_kind",
        "label",
        "model",
        "prompt_version",
        "started_at",
        "finished_at",
        "turns",
        "status",
        "decision",
        "move",
        "reason",
        "error",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "messages",
        "task",
    ],
    "tool_calls": [
        "agent_run_id",
        "seq",
        "tool",
        "result_id",
        "arguments",
        "explanation",
        "ok",
        "error",
        "row_count",
        "duration_ms",
        "result",
    ],
}

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Row = dict[str, Any]


def agent_columns(database_url: str) -> dict[str, list[str]]:
    """Each table of schema `agent` in the test database, with its column names in order."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        inspector = sqlalchemy.inspect(connection)
        found = {
            table: [column["name"] for column in inspector.get_columns(table, schema="agent")]
            for table in inspector.get_table_names(schema="agent")
        }
    engine.dispose()
    return found


def before_agent(config: alembic.config.Config) -> str:
    """The revision one step below the one that adds schema `agent`."""
    script = alembic.script.ScriptDirectory.from_config(config).get_revision(AGENT_REVISION)
    assert script is not None
    assert isinstance(script.down_revision, str)
    return script.down_revision


def forecast_run(**changed: object) -> Row:
    """A finished live baseline run."""
    return {
        "forecast_run_id": uuid.UUID(int=1),
        "source": "baseline",
        "model": "hour_and_day_kind_mean",
        "settings": {"history_days": "all"},
        "as_of": AS_OF,
        "run_kind": "live",
        "label": None,
        "started_at": AS_OF + datetime.timedelta(seconds=5),
        "finished_at": AS_OF + datetime.timedelta(seconds=9),
        "status": "ok",
    } | changed


def forecast(**changed: object) -> Row:
    """The middle forecast of pickups for the hour that ends at 06:00 UTC, from `forecast_run()`."""
    return {
        "forecast_run_id": uuid.UUID(int=1),
        "source": "baseline",
        "as_of": AS_OF,
        "run_kind": "live",
        "station_id": STATION,
        "target": "pickups",
        "target_ts": datetime.datetime(2026, 12, 12, 6, tzinfo=UTC),
        "hours_ahead": 6,
        "level": decimal.Decimal("0.50"),
        "value": 7.25,
    } | changed


def forecast_score(**changed: object) -> Row:
    """The score of `forecast()` once its hour has happened."""
    return {
        "forecast_run_id": uuid.UUID(int=1),
        "source": "baseline",
        "as_of": AS_OF,
        "run_kind": "live",
        "station_id": STATION,
        "target": "pickups",
        "target_ts": datetime.datetime(2026, 12, 12, 6, tzinfo=UTC),
        "hours_ahead": 6,
        "actual": 9.0,
        "middle": 7.25,
        "error": -1.75,
    } | changed


def plan(**changed: object) -> Row:
    """A drafted plan for one open station, before any review."""
    return {
        "plan_run_id": uuid.UUID(int=2),
        "station_id": STATION,
        "run_kind": "live",
        "label": None,
        "as_of": AS_OF,
        "plan_date": datetime.date(2026, 12, 12),
        "forecast_run_id": uuid.UUID(int=1),
        "docks": 25,
        "count_at_0130": 23,
        "station_state": "open",
        "target": 3,
        "good_low": 2,
        "good_high": 4,
        "turned_away_at_count": 59.5,
        "turned_away_at_target": 39.25,
        "anchor_drain_more": 8,
        "anchor_fill_more": 1,
        "draft_move": -20,
        "draft_rule": "move",
        "review": "pending",
        "final_move": None,
        "reason": None,
        "agent_run_id": None,
        "published_at": None,
    } | changed


def plan_curve(**changed: object) -> Row:
    """One point of the turned-away curve of `plan()`."""
    return {
        "plan_run_id": uuid.UUID(int=2),
        "station_id": STATION,
        "start_count": 3,
        "turned_away": 39.25,
        "no_bike": 0.5,
        "no_dock": 38.75,
    } | changed


def plan_score(**changed: object) -> Row:
    """The real day replayed from the draft's starting count of `plan()`."""
    return {
        "plan_run_id": uuid.UUID(int=2),
        "station_id": STATION,
        "plan_date": datetime.date(2026, 12, 12),
        "which": "draft",
        "start_count": 3,
        "turned_away": 41.0,
        "no_bike": 1.0,
        "no_dock": 40.0,
    } | changed


def agent_run(**changed: object) -> Row:
    """A finished review of `plan()` that changed the move."""
    return {
        "agent_run_id": uuid.UUID(int=3),
        "plan_run_id": uuid.UUID(int=2),
        "station_id": STATION,
        "run_kind": "live",
        "label": None,
        "model": "mistral-large",
        "prompt_version": "v1",
        "started_at": AS_OF + datetime.timedelta(minutes=1),
        "finished_at": AS_OF + datetime.timedelta(minutes=3),
        "turns": 7,
        "status": "ok",
        "decision": "change",
        "move": -22,
        "reason": "A march passes here tomorrow [w1].",
        "error": None,
        "input_tokens": 12_000,
        "output_tokens": 800,
        "cost_usd": decimal.Decimal("0.031250"),
        "messages": [{"role": "system", "content": "rules"}, {"role": "user", "content": "brief"}],
        "task": "plan_review",
    } | changed


def tool_call(**changed: object) -> Row:
    """The first tool call of `agent_run()`: one SQL query."""
    return {
        "agent_run_id": uuid.UUID(int=3),
        "seq": 1,
        "tool": "query_data",
        "result_id": "q1",
        "arguments": {"query": "select 1 limit 1", "explanation": "Is the database there?"},
        "explanation": "Is the database there?",
        "ok": True,
        "error": None,
        "row_count": 1,
        "duration_ms": 12,
        "result": {"rows": [[1]]},
    } | changed


# One valid row per table, parents first.
ONE_OF_EACH: list[tuple[type[Base], Row]] = [
    (ForecastRun, forecast_run()),
    (Forecast, forecast()),
    (ForecastScore, forecast_score()),
    (Plan, plan()),
    (PlanCurve, plan_curve()),
    (PlanScore, plan_score()),
    (AgentRun, agent_run()),
    (ToolCall, tool_call()),
]


async def save(session_factory: SessionFactory, model: type[Base], rows: Sequence[Row]) -> None:
    """Upsert `rows` into `model`'s table."""
    async with session_factory() as session, session.begin():
        await db.upsert(session, model, rows)


async def save_parents_of(session_factory: SessionFactory, model: type[Base]) -> None:
    """Save the valid rows of every table that comes before `model` in `ONE_OF_EACH`."""
    for parent, row in ONE_OF_EACH:
        if parent is model:
            return
        await save(session_factory, parent, [row])


def test_upgrade_head_creates_the_eight_agent_tables_with_the_contract_columns(
    database_url: str,
) -> None:
    assert agent_columns(database_url) == COLUMNS


async def test_one_row_of_each_table_reads_back_as_it_was_saved(
    session_factory: SessionFactory,
) -> None:
    for model, row in ONE_OF_EACH:
        await save(session_factory, model, [row])

    for model, row in ONE_OF_EACH:
        async with session_factory() as session:
            found = (await session.execute(sqlalchemy.select(model.__table__))).mappings().all()
        assert [dict(saved) for saved in found] == [row], model.__tablename__


@pytest.mark.parametrize(
    ("model", "row"),
    [
        (ForecastRun, forecast_run(source="guess")),
        (ForecastRun, forecast_run(run_kind="test")),
        (ForecastRun, forecast_run(status="done")),
        (Forecast, forecast(source="guess")),
        (Forecast, forecast(run_kind="test")),
        (Forecast, forecast(target="trips")),
        (Forecast, forecast(hours_ahead=0)),
        (Forecast, forecast(hours_ahead=25)),
        (Forecast, forecast(level=decimal.Decimal("0.30"))),
        (ForecastScore, forecast_score(source="guess")),
        (ForecastScore, forecast_score(run_kind="test")),
        (ForecastScore, forecast_score(target="trips")),
        (ForecastScore, forecast_score(hours_ahead=0)),
        (ForecastScore, forecast_score(hours_ahead=25)),
        (Plan, plan(run_kind="test")),
        (Plan, plan(station_state="closed")),
        (Plan, plan(draft_rule="skip")),
        (Plan, plan(review="done")),
        (PlanCurve, plan_curve(start_count=-1)),
        (PlanScore, plan_score(which="llm")),
        (PlanScore, plan_score(start_count=-1)),
        (AgentRun, agent_run(run_kind="test")),
        (AgentRun, agent_run(status="running")),
        (AgentRun, agent_run(decision="maybe")),
    ],
)
async def test_a_value_outside_the_contract_is_refused(
    session_factory: SessionFactory, model: type[Base], row: Row
) -> None:
    await save_parents_of(session_factory, model)

    with pytest.raises(sqlalchemy.exc.IntegrityError, match="violates check constraint"):
        await save(session_factory, model, [row])


# Every value the contract allows, per table and column, written out a second time here.
ALLOWED: list[tuple[type[Base], Any, str, list[Any]]] = [
    (ForecastRun, forecast_run, "source", ["timestral", "baseline"]),
    (ForecastRun, forecast_run, "run_kind", ["live", "replay"]),
    (ForecastRun, forecast_run, "status", ["running", "ok", "failed"]),
    (Forecast, forecast, "source", ["timestral", "baseline"]),
    (Forecast, forecast, "run_kind", ["live", "replay"]),
    (Forecast, forecast, "target", ["pickups", "returns", "bikes_available"]),
    (Forecast, forecast, "hours_ahead", [1, 24]),
    (ForecastScore, forecast_score, "source", ["timestral", "baseline"]),
    (ForecastScore, forecast_score, "run_kind", ["live", "replay"]),
    (ForecastScore, forecast_score, "target", ["pickups", "returns", "bikes_available"]),
    (ForecastScore, forecast_score, "hours_ahead", [1, 24]),
    (Plan, plan, "run_kind", ["live", "replay"]),
    (Plan, plan, "station_state", ["open", "shut", "silent"]),
    (Plan, plan, "draft_rule", ["move", "in_good_range", "shut", "silent"]),
    (Plan, plan, "review", ["pending", "kept", "changed", "not_reviewed", "not_needed"]),
    (PlanCurve, plan_curve, "start_count", [0]),
    (PlanScore, plan_score, "which", ["as_it_was", "draft", "final", "perfect"]),
    (PlanScore, plan_score, "start_count", [0]),
    (AgentRun, agent_run, "run_kind", ["live", "replay"]),
    (AgentRun, agent_run, "status", ["ok", "failed", "turn_cap"]),
    (AgentRun, agent_run, "decision", ["keep", "change", None]),
]


@pytest.mark.parametrize(
    ("model", "make", "column", "value"),
    [(model, make, column, value) for model, make, column, values in ALLOWED for value in values],
)
async def test_every_value_the_contract_allows_is_accepted(
    session_factory: SessionFactory, model: type[Base], make: Any, column: str, value: object
) -> None:
    await save_parents_of(session_factory, model)

    await save(session_factory, model, [make(**{column: value})])

    async with session_factory() as session:
        found = await session.scalars(sqlalchemy.select(model.__table__.c[column]))
    assert found.all() == [value]


def test_the_value_lists_in_python_are_the_contract_ones() -> None:
    assert [
        list(values)
        for values in (
            tables.Source,
            tables.RunKind,
            tables.ForecastRunStatus,
            tables.Target,
            tables.StationState,
            tables.DraftRule,
            tables.Review,
            tables.Which,
            tables.AgentRunStatus,
            tables.Decision,
        )
    ] == [
        ["timestral", "baseline"],
        ["live", "replay"],
        ["running", "ok", "failed"],
        ["pickups", "returns", "bikes_available"],
        ["open", "shut", "silent"],
        ["move", "in_good_range", "shut", "silent"],
        ["pending", "kept", "changed", "not_reviewed", "not_needed"],
        ["as_it_was", "draft", "final", "perfect"],
        ["ok", "failed", "turn_cap"],
        ["keep", "change"],
    ]
    assert [str(level) for level in tables.LEVELS] == ["0.10", "0.25", "0.50", "0.75", "0.90"]
    assert tables.MIDDLE in tables.LEVELS
    assert tables.MAX_HOURS_AHEAD == 24


async def test_a_missing_tool_result_is_saved_as_sql_null_not_as_json_null(
    session_factory: SessionFactory,
) -> None:
    await save_parents_of(session_factory, ToolCall)

    await save(session_factory, ToolCall, [tool_call(ok=False, error="timeout", result=None)])

    async with session_factory() as session:
        found = await session.scalars(
            sqlalchemy.select(ToolCall.seq).where(ToolCall.result.is_(sqlalchemy.null()))
        )
    assert found.all() == [1]


@pytest.mark.parametrize(
    ("model", "row"),
    [
        (ForecastRun, forecast_run(settings=None)),
        (AgentRun, agent_run(messages=None)),
        (ToolCall, tool_call(arguments=None)),
    ],
)
async def test_a_required_json_column_refuses_none(
    session_factory: SessionFactory, model: type[Base], row: Row
) -> None:
    await save_parents_of(session_factory, model)

    with pytest.raises(sqlalchemy.exc.IntegrityError, match="violates not-null constraint"):
        await save(session_factory, model, [row])


@pytest.mark.parametrize(
    ("model", "row"),
    [
        (Forecast, forecast(forecast_run_id=uuid.UUID(int=99))),
        (ForecastScore, forecast_score(forecast_run_id=uuid.UUID(int=99))),
        (Plan, plan(forecast_run_id=uuid.UUID(int=99))),
        (PlanCurve, plan_curve(plan_run_id=uuid.UUID(int=99))),
        (PlanCurve, plan_curve(station_id=STATION + 1)),
        (PlanScore, plan_score(plan_run_id=uuid.UUID(int=99))),
        (AgentRun, agent_run(plan_run_id=uuid.UUID(int=99))),
        (ToolCall, tool_call(agent_run_id=uuid.UUID(int=99))),
    ],
)
async def test_a_row_whose_parent_does_not_exist_is_refused(
    session_factory: SessionFactory, model: type[Base], row: Row
) -> None:
    await save_parents_of(session_factory, model)

    with pytest.raises(sqlalchemy.exc.IntegrityError, match="violates foreign key constraint"):
        await save(session_factory, model, [row])


async def test_an_anomaly_triage_run_saves_with_no_plan_and_a_plan_review_never_does(
    session_factory: SessionFactory,
) -> None:
    triage = agent_run(task="anomaly_triage", plan_run_id=None, decision=None, move=None)

    # No plan row exists at all: a triage run needs none.
    await save(session_factory, AgentRun, [triage])

    async with session_factory() as session:
        saved = await session.get_one(AgentRun, triage["agent_run_id"])
    assert (saved.task, saved.plan_run_id) == ("anomaly_triage", None)
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="plan_review_has_a_plan"):
        await save(session_factory, AgentRun, [agent_run(plan_run_id=None)])
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="task_known"):
        await save(session_factory, AgentRun, [agent_run(task="chat")])


async def test_a_run_saved_without_a_task_is_a_plan_review(
    session_factory: SessionFactory,
) -> None:
    await save_parents_of(session_factory, AgentRun)
    row = agent_run()
    del row["task"]

    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.insert(AgentRun).values(row))

    async with session_factory() as session:
        assert (await session.get_one(AgentRun, row["agent_run_id"])).task == "plan_review"


def test_the_task_revision_can_be_undone_and_applied_again(database_url: str) -> None:
    config = alembic_config(database_url)

    config.output_buffer = io.StringIO()
    alembic.command.upgrade(config, f"{AGENT_REVISION}:head", sql=True)
    upgrade = config.output_buffer.getvalue()
    assert upgrade.index("SET LOCAL lock_timeout = '5s'") < upgrade.index("ALTER TABLE agent.")

    alembic.command.downgrade(config, AGENT_REVISION)
    try:
        engine = sqlalchemy.create_engine(database_url)
        with engine.connect() as connection:
            columns = sqlalchemy.inspect(connection).get_columns("agent_runs", schema="agent")
        engine.dispose()
        nullable = {column["name"]: column["nullable"] for column in columns}
        assert "task" not in nullable
        assert nullable["plan_run_id"] is False
    finally:
        alembic.command.upgrade(config, "head")

    assert agent_columns(database_url) == COLUMNS


async def test_a_run_can_save_all_five_levels_of_one_hour(
    session_factory: SessionFactory,
) -> None:
    levels = [decimal.Decimal(text) for text in ("0.10", "0.25", "0.50", "0.75", "0.90")]
    await save(session_factory, ForecastRun, [forecast_run(source="timestral")])

    await save(
        session_factory,
        Forecast,
        [forecast(source="timestral", level=level, value=float(level)) for level in levels],
    )

    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(Forecast.level, Forecast.value).order_by(Forecast.level)
        )
    assert [tuple(row) for row in found] == [(level, float(level)) for level in levels]


def test_the_agent_revision_can_be_undone_and_applied_again(database_url: str) -> None:
    config = alembic_config(database_url)

    alembic.command.downgrade(config, before_agent(config))
    try:
        engine = sqlalchemy.create_engine(database_url)
        with engine.connect() as connection:
            schemas = sqlalchemy.inspect(connection).get_schema_names()
        engine.dispose()
        assert "agent" not in schemas
    finally:
        alembic.command.upgrade(config, "head")

    assert agent_columns(database_url) == COLUMNS


def test_the_agent_revision_sets_a_lock_timeout_before_it_changes_anything(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    before = before_agent(config)

    config.output_buffer = io.StringIO()
    alembic.command.upgrade(config, f"{before}:{AGENT_REVISION}", sql=True)
    upgrade = config.output_buffer.getvalue()
    config.output_buffer = io.StringIO()
    alembic.command.downgrade(config, f"{AGENT_REVISION}:{before}", sql=True)
    downgrade = config.output_buffer.getvalue()

    for sql, first_change in ((upgrade, "CREATE SCHEMA agent"), (downgrade, "DROP TABLE agent.")):
        assert first_change in sql
        assert sql.index("SET LOCAL lock_timeout = '5s'") < sql.index(first_change)
