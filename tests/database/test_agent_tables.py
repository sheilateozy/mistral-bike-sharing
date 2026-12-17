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
from velib.agent import tables
from velib.agent.tables import (
    AgentHour,
    AgentRun,
    Anomaly,
    Forecast,
    ForecastRun,
    Need,
    StationDecision,
    ToolCall,
)
from velib.shared import database
from velib.shared.database_tables import Base

UTC = datetime.UTC
AGENT_REVISION = "8a3eed4069b1"
# The last revision before the nightly design's tables and columns were removed.
BEFORE_REMOVAL = "c71e4d9a2b58"
AS_OF = datetime.datetime(2026, 12, 12, 0, 30, tzinfo=UTC)
# The hourly job's clock: the end of the last whole hour.
CLOCK = datetime.datetime(2026, 12, 12, 14, tzinfo=UTC)
STATION = 213688169

# The contract the forecaster and the review code are written against.
COLUMNS = {
    "evals": [
        "eval_id",
        "metric",
        "agent_run_id",
        "run_kind",
        "label",
        "paris_day",
        "clock",
        "value",
        "details",
        "judged_by",
        "created_at",
    ],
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
    "agent_runs": [
        "agent_run_id",
        "station_id",
        "run_kind",
        "label",
        "model",
        "prompt_version",
        "started_at",
        "finished_at",
        "turns",
        "status",
        "error",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "messages",
        "task",
        "clock",
        "settings",
        "reply_seconds",
    ],
    "tool_calls": [
        "agent_run_id",
        "seq",
        "tool",
        "result_id",
        "arguments",
        "objective",
        "ok",
        "error",
        "row_count",
        "duration_ms",
        "result",
    ],
    "agent_hours": [
        "hour_id",
        "clock",
        "run_kind",
        "label",
        "status",
        "why",
        "forecast_run_id",
        "started_at",
        "finished_at",
    ],
    "needs": [
        "hour_id",
        "clock",
        "station_id",
        "status",
        "rank",
        "name",
        "bikes_now",
        "docks",
        "direction",
        "bikes_needed",
        "by_when",
        "deadline_ts",
        "chance",
        "riders_expected",
        "steps",
        "state",
        "threshold",
        "sizing_rule",
        "turned_away",
    ],
    "anomalies": [
        "hour_id",
        "clock",
        "station_id",
        "kind",
        "forecast_run_id",
        "trips_real",
        "trips_bottom",
        "trips_middle",
        "trips_top",
        "pickups_real",
        "pickups_bottom",
        "pickups_middle",
        "pickups_top",
        "outcome",
        "explained",
    ],
    "decisions": [
        "hour_id",
        "clock",
        "station_id",
        "source",
        "agent_run_id",
        "on_need_list",
        "anomaly_fired",
        "decision",
        "direction",
        "bikes_needed",
        "by_when",
        "deadline_ts",
        "reason",
        "reports",
        "saved_at",
    ],
}

# The contract below revision b4f80c6a2d17, before the agent chose the move: needs had
# no `turned_away`, and decisions still held the note for the next run.
COLUMNS_BEFORE_AGENT_CHOOSES = COLUMNS | {
    "needs": [name for name in COLUMNS["needs"] if name != "turned_away"],
    "decisions": [*COLUMNS["decisions"], "note_for_next_run"],
}

# The same contract at revision c71e4d9a2b58, before the nightly design was removed:
# its three plan tables and forecast scores, and four more columns of agent_runs.
# The eval's score rows (3da93b6ccdc7) come after the removal, so they aren't here.
COLUMNS_BEFORE_REMOVAL = {
    **{table: names for table, names in COLUMNS_BEFORE_AGENT_CHOOSES.items() if table != "evals"},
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
        *COLUMNS["agent_runs"][1:10],
        "decision",
        "move",
        "reason",
        *(name for name in COLUMNS["agent_runs"][10:] if name != "reply_seconds"),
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
    """A finished live Timestral run."""
    return {
        "forecast_run_id": uuid.UUID(int=1),
        "source": "timestral",
        "model": "timestral-small",
        "settings": {"context_hours": 672},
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
        "source": "timestral",
        "as_of": AS_OF,
        "run_kind": "live",
        "station_id": STATION,
        "target": "pickups",
        "target_ts": datetime.datetime(2026, 12, 12, 6, tzinfo=UTC),
        "hours_ahead": 6,
        "level": decimal.Decimal("0.50"),
        "value": 7.25,
    } | changed


# A run saves each tool's whole definition; a name and a description are what readers use.
TOOLS = [{"type": "function", "function": {"name": "query_data", "description": "Runs SQL."}}]


def agent_run(**changed: object) -> Row:
    """A finished station run of the hourly job at `CLOCK`."""
    return {
        "agent_run_id": uuid.UUID(int=3),
        "station_id": STATION,
        "run_kind": "live",
        "label": None,
        "model": "mistral-large",
        "prompt_version": "v1",
        "started_at": AS_OF + datetime.timedelta(minutes=1),
        "finished_at": AS_OF + datetime.timedelta(minutes=3),
        "turns": 7,
        "status": "ok",
        "error": None,
        "input_tokens": 12_000,
        "output_tokens": 800,
        "cost_usd": decimal.Decimal("0.031250"),
        "messages": [{"role": "system", "content": "rules"}, {"role": "user", "content": "brief"}],
        "task": "station",
        "clock": CLOCK,
        "settings": {"model": "mistral-large", "max_turns": 100, "tools": TOOLS},
        "reply_seconds": [2.5, 0.75, 11.125],
    } | changed


def tool_call(**changed: object) -> Row:
    """The first tool call of `agent_run()`: one SQL query."""
    return {
        "agent_run_id": uuid.UUID(int=3),
        "seq": 1,
        "tool": "query_data",
        "result_id": "q1",
        "arguments": {"query": "select 1 limit 1", "explanation": "Is the database there?"},
        "objective": "Is the database there?",
        "ok": True,
        "error": None,
        "row_count": 1,
        "duration_ms": 12,
        "result": {"rows": [[1]]},
    } | changed


def agent_hour(**changed: object) -> Row:
    """The live hourly job's hour at 14:00 UTC, finished, on `forecast_run()`."""
    return {
        "hour_id": uuid.UUID(int=4),
        "clock": CLOCK,
        "run_kind": "live",
        "label": None,
        "status": "ok",
        "why": None,
        "forecast_run_id": uuid.UUID(int=1),
        "started_at": CLOCK + datetime.timedelta(minutes=9),
        "finished_at": CLOCK + datetime.timedelta(minutes=14),
    } | changed


def need(**changed: object) -> Row:
    """The top station of `agent_hour()`'s need list: with no move, 4.5 riders are turned away.

    It holds no move, chance or threshold: the agent chooses the move. Only hours run
    before 17 December 2026 hold those, and the rule that sized the move (see `old_need()`).
    """
    return {
        "hour_id": uuid.UUID(int=4),
        "clock": CLOCK,
        "station_id": STATION,
        "status": "listed",
        "rank": 1,
        "name": "Godard",
        "bikes_now": 2,
        "docks": 25,
        "direction": None,
        "bikes_needed": None,
        "by_when": None,
        "deadline_ts": None,
        "chance": None,
        "riders_expected": None,
        "steps": [{"chance_empty": 0.62, "bikes_middle": 0.4, "usual_riders": 7.0}],
        "state": {"is_renting": True, "hours_since_last_trip": 0.5},
        "threshold": None,
        "sizing_rule": None,
        "turned_away": 4.5,
    } | changed


def old_need(**changed: object) -> Row:
    """`need()` as an hour run before 17 December 2026 saved it: with code's move, add 6 by 16:00."""
    return (
        need(
            direction="add_bikes",
            bikes_needed=6,
            by_when="16:00",
            deadline_ts=CLOCK + datetime.timedelta(hours=1),
            chance=0.62,
            riders_expected=7.5,
            threshold=decimal.Decimal("0.30"),
            sizing_rule="cover_the_middle_forecast",
            turned_away=None,
        )
        | changed
    )


def anomaly(**changed: object) -> Row:
    """A station of `agent_hour()` with far fewer trips than the forecast said, sent to the agent."""
    return {
        "hour_id": uuid.UUID(int=4),
        "clock": CLOCK,
        "station_id": STATION,
        "kind": "quiet",
        "forecast_run_id": uuid.UUID(int=1),
        "trips_real": 1,
        "trips_bottom": 6.5,
        "trips_middle": 14.0,
        "trips_top": 22.5,
        "pickups_real": 0,
        "pickups_bottom": 3.0,
        "pickups_middle": 7.0,
        "pickups_top": 11.5,
        "outcome": "sent",
        "explained": "explained",
    } | changed


def station_decision(**changed: object) -> Row:
    """What the agent chose for the station of `need()`: add 8 bikes now."""
    return {
        "hour_id": uuid.UUID(int=4),
        "clock": CLOCK,
        "station_id": STATION,
        "source": "agent",
        "agent_run_id": uuid.UUID(int=3),
        "on_need_list": True,
        "anomaly_fired": True,
        "decision": None,
        "direction": "add_bikes",
        "bikes_needed": 8,
        "by_when": "now",
        "deadline_ts": CLOCK,
        "reason": "Works close the station's neighbour [w1].",
        "reports": [{"text": "Two docks are broken.", "cites": ["q1"]}],
        "saved_at": CLOCK + datetime.timedelta(minutes=13),
    } | changed


# One valid row per table, parents first.
ONE_OF_EACH: list[tuple[type[Base], Row]] = [
    (ForecastRun, forecast_run()),
    (Forecast, forecast()),
    (AgentRun, agent_run()),
    (ToolCall, tool_call()),
    (AgentHour, agent_hour()),
    (Need, need()),
    (Anomaly, anomaly()),
    (StationDecision, station_decision()),
]


async def save(session_factory: SessionFactory, model: type[Base], rows: Sequence[Row]) -> None:
    """Upsert `rows` into `model`'s table."""
    async with session_factory() as session, session.begin():
        await database.upsert(session, model, rows)


async def save_parents_of(session_factory: SessionFactory, model: type[Base]) -> None:
    """Save the valid rows of every table that comes before `model` in `ONE_OF_EACH`."""
    for parent, row in ONE_OF_EACH:
        if parent is model:
            return
        await save(session_factory, parent, [row])


def test_upgrade_head_creates_every_agent_table_with_the_contract_columns(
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
        (Forecast, forecast(level=decimal.Decimal("0.33"))),
        (ForecastRun, forecast_run(source="baseline")),
        (Forecast, forecast(source="baseline")),
        (AgentRun, agent_run(run_kind="test")),
        (AgentRun, agent_run(status="running")),
        (AgentRun, agent_run(task="plan_review")),
        (AgentRun, agent_run(task="anomaly_triage")),
        (AgentHour, agent_hour(run_kind="test")),
        (AgentHour, agent_hour(status="failed")),
        (AgentHour, agent_hour(label="set1")),
        (AgentHour, agent_hour(run_kind="replay", label=None)),
        (Need, need(status="skipped")),
        (Need, need(direction="move_bikes")),
        (Need, need(rank=0)),
        (Need, need(bikes_needed=-1)),
        (Need, need(rank=None)),
        (Need, need(turned_away=None)),
        (Need, old_need(direction=None)),
        (Need, need(status="no_reading")),
        (Anomaly, anomaly(kind="odd")),
        (Anomaly, anomaly(outcome="dropped")),
        (Anomaly, anomaly(explained="maybe")),
        (Anomaly, anomaly(outcome="held_back")),
        (StationDecision, station_decision(source="human")),
        (StationDecision, station_decision(decision="maybe")),
        (StationDecision, station_decision(direction="move_bikes")),
        (StationDecision, station_decision(bikes_needed=-1)),
        (StationDecision, station_decision(source="fallback")),
        (StationDecision, station_decision(source="failed", decision="keep")),
        (StationDecision, station_decision(source="failed", decision="change")),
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
    (ForecastRun, forecast_run, "source", ["timestral"]),
    (ForecastRun, forecast_run, "run_kind", ["live", "replay"]),
    (ForecastRun, forecast_run, "status", ["running", "ok", "failed"]),
    (Forecast, forecast, "source", ["timestral"]),
    (Forecast, forecast, "run_kind", ["live", "replay"]),
    (Forecast, forecast, "target", ["pickups", "returns", "bikes_available"]),
    (Forecast, forecast, "hours_ahead", [1, 24]),
    (AgentRun, agent_run, "run_kind", ["live", "replay"]),
    (AgentRun, agent_run, "status", ["ok", "failed", "turn_cap"]),
    (AgentRun, agent_run, "task", ["station"]),
    (AgentHour, agent_hour, "status", ["running", "ok", "missed"]),
    (Need, need, "rank", [1, 5]),
    (Need, need, "direction", ["add_bikes", "remove_bikes", None]),
    (Need, need, "bikes_needed", [0, None]),
    (Need, need, "sizing_rule", ["weighted_mean_flows", None]),
    (Need, need, "turned_away", [1.0]),
    (Need, old_need, "turned_away", [None]),
    (Need, need, "chance", [0.62, None]),
    (Need, need, "threshold", [decimal.Decimal("0.01"), None]),
    (Anomaly, anomaly, "kind", ["quiet", "surge"]),
    (Anomaly, anomaly, "explained", ["explained", "not_explained", None]),
    (StationDecision, station_decision, "decision", ["keep", "change", None]),
    (StationDecision, station_decision, "source", ["agent", "failed"]),
    (StationDecision, station_decision, "direction", ["add_bikes", "remove_bikes", None]),
    (StationDecision, station_decision, "bikes_needed", [0]),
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
            tables.AgentRunStatus,
            tables.Decision,
            tables.Task,
            tables.HourStatus,
            tables.NeedStatus,
            tables.Direction,
            tables.AnomalyKind,
            tables.AnomalyOutcome,
            tables.Explained,
            tables.DecisionSource,
        )
    ] == [
        ["timestral"],
        ["live", "replay"],
        ["running", "ok", "failed"],
        ["pickups", "returns", "bikes_available"],
        ["ok", "failed", "turn_cap"],
        ["keep", "change"],
        ["station"],
        ["running", "ok", "missed"],
        ["listed", "no_reading", "no_forecast"],
        ["add_bikes", "remove_bikes"],
        ["quiet", "surge"],
        ["sent", "held_back"],
        ["explained", "not_explained"],
        ["agent", "failed"],
    ]
    assert tables.MIDDLE in tables.KNOTS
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
        (StationDecision, station_decision(reports=None)),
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
        (ToolCall, tool_call(agent_run_id=uuid.UUID(int=99))),
        (AgentHour, agent_hour(forecast_run_id=uuid.UUID(int=99))),
        (Need, need(hour_id=uuid.UUID(int=99))),
        (Anomaly, anomaly(hour_id=uuid.UUID(int=99))),
        (Anomaly, anomaly(forecast_run_id=uuid.UUID(int=99))),
        (StationDecision, station_decision(hour_id=uuid.UUID(int=99))),
        (StationDecision, station_decision(agent_run_id=uuid.UUID(int=99))),
    ],
)
async def test_a_row_whose_parent_does_not_exist_is_refused(
    session_factory: SessionFactory, model: type[Base], row: Row
) -> None:
    await save_parents_of(session_factory, model)

    with pytest.raises(sqlalchemy.exc.IntegrityError, match="violates foreign key constraint"):
        await save(session_factory, model, [row])


async def test_a_run_saved_without_a_task_is_refused(session_factory: SessionFactory) -> None:
    await save_parents_of(session_factory, AgentRun)
    row = agent_run()
    del row["task"]

    with pytest.raises(sqlalchemy.exc.IntegrityError, match="violates not-null constraint"):
        async with session_factory() as session, session.begin():
            await session.execute(sqlalchemy.insert(AgentRun).values(row))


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


HOURLY_JOB_REVISION = "b7e2c4a91f30"
BEFORE_HOURLY_JOB = "d4628aaecff8"


async def test_one_hour_row_per_clock_per_run_set(session_factory: SessionFactory) -> None:
    await save_parents_of(session_factory, AgentHour)
    await save(session_factory, AgentHour, [agent_hour()])
    replays = [
        agent_hour(hour_id=uuid.UUID(int=10 + number), run_kind="replay", label=label)
        for number, label in enumerate(("set1", "set2"))
    ]

    # A replay set has its own row at the live clock, and two sets don't clash.
    await save(session_factory, AgentHour, replays)

    for twin in (
        agent_hour(hour_id=uuid.UUID(int=20)),
        agent_hour(hour_id=uuid.UUID(int=21), run_kind="replay", label="set1"),
    ):
        with pytest.raises(sqlalchemy.exc.IntegrityError, match="uq_agent_hours_clock"):
            await save(session_factory, AgentHour, [twin])
    async with session_factory() as session:
        found = await session.execute(sqlalchemy.select(AgentHour.run_kind, AgentHour.label))
    assert sorted(found.all(), key=str) == [("live", None), ("replay", "set1"), ("replay", "set2")]


async def test_deleting_an_hour_deletes_its_lists_and_decisions_and_nothing_else(
    session_factory: SessionFactory,
) -> None:
    for model, row in ONE_OF_EACH:
        await save(session_factory, model, [row])

    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.delete(AgentHour))

    async with session_factory() as session:
        for model in (Need, Anomaly, StationDecision):
            assert (await session.scalars(sqlalchemy.select(model.__table__))).all() == []
        assert await session.get(AgentRun, uuid.UUID(int=3)) is not None
        assert await session.get(ForecastRun, uuid.UUID(int=1)) is not None


async def test_a_station_run_saves_with_its_clock(session_factory: SessionFactory) -> None:
    station_run = agent_run()

    await save(session_factory, AgentRun, [station_run])

    async with session_factory() as session:
        saved = await session.get_one(AgentRun, station_run["agent_run_id"])
    assert (saved.task, saved.clock) == ("station", CLOCK)


def empty_the_agent_tables(database_url: str) -> None:
    """Delete every row of schema `agent`: a test before may have left a station run."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            sqlalchemy.text(
                "TRUNCATE "
                + ", ".join(
                    table.fullname
                    for table in Base.metadata.sorted_tables
                    if table.schema == tables.SCHEMA
                )
            )
        )
    engine.dispose()


def test_the_hourly_job_revision_can_be_undone_and_applied_again(database_url: str) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)

    alembic.command.downgrade(config, BEFORE_HOURLY_JOB)
    try:
        found = agent_columns(database_url)
        assert set(found) == set(COLUMNS_BEFORE_REMOVAL) - {
            "agent_hours",
            "needs",
            "anomalies",
            "decisions",
        }
        assert found["tool_calls"] == [
            "explanation" if name == "objective" else name for name in COLUMNS["tool_calls"]
        ]
        assert "clock" not in found["agent_runs"]
    finally:
        alembic.command.upgrade(config, "head")
    assert agent_columns(database_url) == COLUMNS

    # Once more over itself: nothing fails and nothing changes. The revisions up to
    # c71e4d9a2b58 make the plan tables and views that 4e7b65011bee removes, so they
    # run over themselves below it, and 4e7b65011bee over itself at the end.
    alembic.command.downgrade(config, BEFORE_REMOVAL)
    try:
        alembic.command.stamp(config, BEFORE_HOURLY_JOB)
        alembic.command.upgrade(config, BEFORE_REMOVAL)
        # Going back puts the removed columns at the end of their table.
        found = agent_columns(database_url)
        assert {table: sorted(names) for table, names in found.items()} == {
            table: sorted(names) for table, names in COLUMNS_BEFORE_REMOVAL.items()
        }
    finally:
        alembic.command.upgrade(config, "head")
    alembic.command.stamp(config, BEFORE_REMOVAL)
    alembic.command.upgrade(config, "head")
    assert agent_columns(database_url) == COLUMNS


def test_the_hourly_job_revision_is_not_undone_while_a_station_run_exists(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    engine = sqlalchemy.create_engine(database_url)
    station_run = agent_run()
    with engine.begin() as connection:
        connection.execute(sqlalchemy.insert(AgentRun).values(station_run))
    try:
        with pytest.raises(sqlalchemy.exc.IntegrityError, match="task_known"):
            alembic.command.downgrade(config, BEFORE_HOURLY_JOB)
        # The whole downgrade was rolled back: the new tables are still there.
        assert agent_columns(database_url) == COLUMNS
    finally:
        with engine.begin() as connection:
            connection.execute(sqlalchemy.delete(AgentRun))
        engine.dispose()
        alembic.command.upgrade(config, "head")


def test_the_hourly_job_revisions_set_a_lock_timeout_before_they_change_anything(
    database_url: str,
) -> None:
    config = alembic_config(database_url)

    config.output_buffer = io.StringIO()
    alembic.command.upgrade(config, f"{BEFORE_HOURLY_JOB}:head", sql=True)
    upgrade = config.output_buffer.getvalue()
    config.output_buffer = io.StringIO()
    alembic.command.downgrade(config, f"head:{BEFORE_HOURLY_JOB}", sql=True)
    downgrade = config.output_buffer.getvalue()

    for sql in (upgrade, downgrade):
        # Each revision's SQL starts with a "-- Running upgrade A -> B" line.
        revisions = sql.split("-- Running ")[1:]
        # The hourly job's 5, the nightly agent's removal, the reply times, the score rows,
        # the activity page's role, the agent's narrower one, the agent choosing the move,
        # then the end of the note for the next run.
        assert len(revisions) == 12
        for revision in revisions:
            first_statement = revision.split("\n", 1)[1].strip().split(";")[0]
            assert first_statement == "SET LOCAL lock_timeout = '5s'", revision


FORECAST_VIEWS_OF_THE_JOB = ("forecast_runs", "forecasts")


def asof_views(
    database_url: str, names: Sequence[str] = FORECAST_VIEWS_OF_THE_JOB
) -> dict[str, tuple[Any, ...]]:
    """Each of these views of schema asof: its query, options, grants and columns."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        found = {
            name: tuple(
                connection.execute(
                    sqlalchemy.text(
                        "SELECT pg_get_viewdef(c.oid), c.reloptions,"
                        # No list of grants means the owner's alone, as a list of only those does.
                        " coalesce(c.relacl, acldefault('r', c.relowner))::text,"
                        " (SELECT array_agg(a.attname || ' ' || format_type(a.atttypid, a.atttypmod)"
                        "  ORDER BY a.attnum) FROM pg_attribute a"
                        "  WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped)"
                        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                        " WHERE n.nspname = 'asof' AND c.relname = :name"
                    ),
                    {"name": name},
                ).one()
            )
            for name in names
        }
    engine.dispose()
    return found


def test_undoing_the_run_details_revision_puts_the_forecast_views_back_as_they_were(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    alembic.command.downgrade(config, "b7e2c4a91f30")
    try:
        alembic.command.upgrade(config, "e5a1d8c3f702")
        made = asof_views(database_url)
        alembic.command.upgrade(config, "head")
        assert asof_views(database_url) != made

        alembic.command.downgrade(config, "e5a1d8c3f702")

        assert asof_views(database_url) == made
    finally:
        alembic.command.upgrade(config, "head")


def test_ending_the_note_takes_only_its_column_from_the_view_and_undoing_puts_it_back(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    # Back past the revision that first made the view, so it's that one's view we start from.
    alembic.command.downgrade(config, "b7e2c4a91f30")
    try:
        alembic.command.upgrade(config, "b4f80c6a2d17")
        query, options, grants, columns = asof_views(database_url, ["decisions"])["decisions"]
        alembic.command.upgrade(config, "c93e5f7a1b46")

        without = asof_views(database_url, ["decisions"])["decisions"]
        assert without[0] == query.replace(",\n    note_for_next_run", "")
        assert without[1:] == (options, grants, columns[:-1])
        assert columns[-1] == "note_for_next_run text"

        alembic.command.downgrade(config, "b4f80c6a2d17")
        back = asof_views(database_url, ["decisions"])["decisions"]
        assert back == (query, options, grants, columns)
    finally:
        alembic.command.upgrade(config, "head")


def needs_checks(database_url: str) -> dict[str, str]:
    """The CHECK constraints of agent.needs, by name."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        found = dict(
            connection.execute(
                sqlalchemy.text(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
                    " WHERE conrelid = 'agent.needs'::regclass AND contype = 'c'"
                )
            ).all()
        )
    engine.dispose()
    return found


def listed_need(rank: int) -> Row:
    """A listed station of a saved hour at `rank`."""
    return {
        "hour_id": uuid.UUID(int=900),
        "clock": CLOCK,
        "station_id": STATION,
        "status": "listed",
        "rank": rank,
        "direction": "add_bikes",
        "bikes_needed": 3,
        "chance": 0.4,
        "riders_expected": 5.0,
        "threshold": decimal.Decimal("0.01"),
        "sizing_rule": "weighted_mean_flows",
    }


def test_a_need_list_may_rank_past_five_but_never_below_one(database_url: str) -> None:
    empty_the_agent_tables(database_url)
    engine = sqlalchemy.create_engine(database_url)
    the_hour = {
        "hour_id": uuid.UUID(int=900),
        "clock": CLOCK,
        "run_kind": "live",
        "label": None,
        "status": "ok",
        "why": None,
        "forecast_run_id": None,
        "started_at": CLOCK,
        "finished_at": CLOCK,
    }
    try:
        with engine.begin() as connection:
            connection.execute(sqlalchemy.insert(AgentHour).values(the_hour))
            connection.execute(sqlalchemy.insert(Need).values(listed_need(rank=8)))
        with (
            pytest.raises(sqlalchemy.exc.IntegrityError, match="rank_from_one"),
            engine.begin() as connection,
        ):
            connection.execute(
                sqlalchemy.update(Need).values(rank=0).where(Need.hour_id == the_hour["hour_id"])
            )
    finally:
        engine.dispose()
        empty_the_agent_tables(database_url)


# The rank check as revision b7e2c4a91f30 made it, as PostgreSQL prints it back.
RANK_ONE_TO_FIVE = "CHECK (((rank >= 1) AND (rank <= 5)))"


def test_undoing_the_uncapped_list_revision_puts_the_rank_check_back(database_url: str) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    try:
        assert needs_checks(database_url)["ck_needs_rank_from_one"] == "CHECK ((rank >= 1))"

        alembic.command.downgrade(config, "adeb005ed167")

        checks = needs_checks(database_url)
        assert checks["ck_needs_rank_range"] == RANK_ONE_TO_FIVE
        assert "ck_needs_rank_from_one" not in checks
    finally:
        alembic.command.upgrade(config, "head")


def test_undoing_the_uncapped_list_revision_fails_while_a_rank_above_five_is_saved(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    engine = sqlalchemy.create_engine(database_url)
    the_hour = {
        "hour_id": uuid.UUID(int=900),
        "clock": CLOCK,
        "run_kind": "live",
        "label": None,
        "status": "ok",
        "why": None,
        "forecast_run_id": None,
        "started_at": CLOCK,
        "finished_at": CLOCK,
    }
    try:
        with engine.begin() as connection:
            connection.execute(sqlalchemy.insert(AgentHour).values(the_hour))
            connection.execute(sqlalchemy.insert(Need).values(listed_need(rank=6)))

        with pytest.raises(sqlalchemy.exc.IntegrityError, match="ck_needs_rank_range"):
            alembic.command.downgrade(config, "adeb005ed167")

        with engine.connect() as connection:
            assert connection.scalar(sqlalchemy.select(Need.rank)) == 6
        assert needs_checks(database_url)["ck_needs_rank_from_one"] == "CHECK ((rank >= 1))"
    finally:
        engine.dispose()
        empty_the_agent_tables(database_url)
        alembic.command.upgrade(config, "head")


REPLY_TIMES_REVISION = "9f1c2e7a4b60"


def test_the_reply_times_revision_can_be_undone_and_applied_again(database_url: str) -> None:
    config = alembic_config(database_url)
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(sqlalchemy.insert(AgentRun).values(**agent_run()))
        alembic.command.downgrade(config, "4e7b65011bee")
        assert "reply_seconds" not in agent_columns(database_url)["agent_runs"]
        alembic.command.upgrade(config, REPLY_TIMES_REVISION)
        # The score rows' table comes with the next revision.
        assert agent_columns(database_url) == {
            table: names
            for table, names in COLUMNS_BEFORE_AGENT_CHOOSES.items()
            if table != "evals"
        }
        with engine.connect() as connection:
            # A run saved before the column has no times: NULL, not an empty list.
            saved = connection.execute(sqlalchemy.select(AgentRun.reply_seconds)).scalar_one()
        assert saved is None
        with engine.connect() as connection:
            kind = connection.execute(
                sqlalchemy.text(
                    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute"
                    " WHERE attrelid = 'agent.agent_runs'::regclass AND attname = 'reply_seconds'"
                )
            ).scalar_one()
        assert kind == "double precision[]"
    finally:
        with engine.begin() as connection:
            connection.execute(sqlalchemy.delete(AgentRun))
        engine.dispose()
        alembic.command.upgrade(config, "head")


AGENT_CHOOSES_REVISION = "b4f80c6a2d17"
BEFORE_AGENT_CHOOSES = "a7d35c1e9f48"
OTHER_STATION = 213688170


def decisions_checks(database_url: str) -> dict[str, str]:
    """The CHECK constraints of agent.decisions, by name."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        found = dict(
            connection.execute(
                sqlalchemy.text(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
                    " WHERE conrelid = 'agent.decisions'::regclass AND contype = 'c'"
                )
            ).all()
        )
    engine.dispose()
    return found


def below_the_revision(row: Row) -> Row:
    """`row` with no `turned_away`: below revision b4f80c6a2d17 the column isn't there."""
    return {key: value for key, value in row.items() if key != "turned_away"}


def save_old_hour(engine: sqlalchemy.Engine, failed_as: str) -> None:
    """An hour as it was saved before the agent chose the move.

    Code listed the station with a move; the agent kept it. At another station the
    run failed and code's move was saved, with source `failed_as`: "fallback" below
    the revision, "failed" above it.
    """
    with engine.begin() as connection:
        connection.execute(sqlalchemy.insert(ForecastRun).values(forecast_run()))
        connection.execute(sqlalchemy.insert(AgentRun).values(agent_run()))
        connection.execute(sqlalchemy.insert(AgentHour).values(agent_hour()))
        connection.execute(sqlalchemy.insert(Need).values(below_the_revision(old_need())))
        connection.execute(
            sqlalchemy.insert(StationDecision).values(
                station_decision(decision="keep", bikes_needed=6, by_when="16:00")
            )
        )
        connection.execute(
            sqlalchemy.insert(StationDecision).values(
                station_decision(
                    station_id=OTHER_STATION,
                    source=failed_as,
                    agent_run_id=None,
                    decision=None,
                    reason=None,
                )
            )
        )


def saved_decisions(engine: sqlalchemy.Engine) -> dict[int, tuple[str, str | None, int]]:
    """Each saved decision's source, decision and bikes, by station."""
    with engine.connect() as connection:
        found = connection.execute(
            sqlalchemy.text(
                "SELECT station_id, source, decision, bikes_needed FROM agent.decisions"
            )
        ).all()
    return {station: (source, decision, bikes) for station, source, decision, bikes in found}


async def test_an_old_agent_row_that_kept_codes_move_still_loads(
    session_factory: SessionFactory,
) -> None:
    await save_parents_of(session_factory, Need)
    await save(session_factory, Need, [old_need()])
    await save(session_factory, StationDecision, [station_decision(decision="keep")])

    async with session_factory() as session:
        need_row = (await session.scalars(sqlalchemy.select(Need))).one()
        decision = (await session.scalars(sqlalchemy.select(StationDecision))).one()
    assert (need_row.direction, need_row.bikes_needed, need_row.sizing_rule) == (
        "add_bikes",
        6,
        "cover_the_middle_forecast",
    )
    assert (decision.source, decision.decision) == (tables.DecisionSource.AGENT, "keep")


def test_the_agent_chooses_revision_renames_a_saved_fallback_and_runs_again_over_itself(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    engine = sqlalchemy.create_engine(database_url)
    try:
        alembic.command.downgrade(config, BEFORE_AGENT_CHOOSES)
        save_old_hour(engine, "fallback")

        alembic.command.upgrade(config, "head")

        upgraded = {
            STATION: ("agent", "keep", 6),
            OTHER_STATION: ("failed", None, 8),
        }
        assert saved_decisions(engine) == upgraded
        # Every statement runs again over itself, and changes nothing.
        alembic.command.stamp(config, BEFORE_AGENT_CHOOSES)
        alembic.command.upgrade(config, "head")
        assert saved_decisions(engine) == upgraded
        assert "ck_decisions_fallback_has_no_decision" not in decisions_checks(database_url)
        assert "ck_needs_listed_has_its_order" in needs_checks(database_url)
        assert "ck_needs_listed_has_a_move" not in needs_checks(database_url)
        # The old need keeps the move it was given.
        with engine.connect() as connection:
            kept = connection.execute(
                sqlalchemy.select(Need.direction, Need.bikes_needed, Need.sizing_rule)
            ).one()
        assert tuple(kept) == ("add_bikes", 6, "cover_the_middle_forecast")
    finally:
        engine.dispose()
        empty_the_agent_tables(database_url)
        alembic.command.upgrade(config, "head")


def test_undoing_the_agent_chooses_revision_keeps_old_rows_and_calls_failed_fallback(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    engine = sqlalchemy.create_engine(database_url)
    try:
        save_old_hour(engine, "failed")

        alembic.command.downgrade(config, BEFORE_AGENT_CHOOSES)

        assert saved_decisions(engine) == {
            STATION: ("agent", "keep", 6),
            OTHER_STATION: ("fallback", None, 8),
        }
        assert "ck_needs_listed_has_a_move" in needs_checks(database_url)
        assert "ck_decisions_fallback_has_no_decision" in decisions_checks(database_url)
        # Below the revision, a listed station must hold a move again.
        with (
            pytest.raises(sqlalchemy.exc.IntegrityError, match="listed_has_a_move"),
            engine.begin() as connection,
        ):
            connection.execute(
                sqlalchemy.insert(Need).values(
                    below_the_revision(
                        old_need(station_id=OTHER_STATION, direction=None, bikes_needed=None)
                    )
                )
            )
    finally:
        engine.dispose()
        empty_the_agent_tables(database_url)
        alembic.command.upgrade(config, "head")


@pytest.mark.parametrize(
    ("model", "row", "refused_by"),
    [
        # Only the missing move stops this one: its threshold and rule are there.
        (
            Need,
            need(threshold=decimal.Decimal("0.30"), sizing_rule="rule"),
            "listed_has_a_move",
        ),
        (
            Need,
            need(status="no_reading", rank=None, turned_away=None, sizing_rule="rule"),
            '"threshold"',
        ),
        (
            Need,
            need(
                status="no_reading", rank=None, turned_away=None, threshold=decimal.Decimal("0.30")
            ),
            '"sizing_rule"',
        ),
        (StationDecision, station_decision(), "fallback_has_no_decision"),
    ],
)
def test_the_agent_chooses_revision_is_not_undone_while_an_hour_run_after_it_is_saved(
    database_url: str, model: type[Base], row: Row, refused_by: str
) -> None:
    """A listed need without a move, a need without a threshold or a sizing rule, or an
    agent's row without keep or change: going back would have to make one up, so it
    fails and changes nothing."""
    config = alembic_config(database_url)
    empty_the_agent_tables(database_url)
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.begin() as connection:
            for parent, parent_row in ONE_OF_EACH:
                if parent is model:
                    break
                if parent is not Need:
                    connection.execute(sqlalchemy.insert(parent).values(parent_row))
            connection.execute(sqlalchemy.insert(model).values(row))

        with pytest.raises(sqlalchemy.exc.IntegrityError, match=refused_by):
            alembic.command.downgrade(config, BEFORE_AGENT_CHOOSES)

        # The whole downgrade was rolled back.
        assert "ck_needs_listed_has_its_order" in needs_checks(database_url)
        assert "ck_decisions_failed_has_no_decision" in decisions_checks(database_url)
    finally:
        engine.dispose()
        empty_the_agent_tables(database_url)
        alembic.command.upgrade(config, "head")
