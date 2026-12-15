"""The agent's tables, in their own Postgres schema `agent`.

Four writers share them. The forecasters write `forecast_runs` and `forecasts`.
The plan code writes `plans`, `plan_curves` and, once the day has happened,
`plan_scores` and `forecast_scores`. The LLM review writes `agent_runs` and
`tool_calls`, and fills in the review columns of `plans`. The hourly job writes
`agent_hours` and, per hour, `needs`, `anomalies` and `decisions`.

Rules every table follows:

- Every time is a `timestamptz` in UTC. `target_ts` is the END of an hour, like
  `ts` in the hourly tables.
- `as_of` is a run's clock: the run used only data stamped at or before it.
- `run_kind` says whether a row comes from a live run or from a replay of a past
  night. `label` names a replay set.
- A fixed set of values (a source, a state, a status) is stored as plain text
  with a CHECK constraint. The `StrEnum` classes here list the values.
- A row id (`forecast_run_id`, `plan_run_id`, `agent_run_id`) is a UUID that the
  writer makes itself, so it can write the child rows in the same transaction.

The models sit on `velib.models.Base`, so Alembic compares them with the
database like every other table.
"""

import datetime
import decimal
import enum
import uuid
from typing import Any

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.orm

from velib.models import TIMESTAMPTZ, Base

SCHEMA = "agent"
# The furthest hour a forecast run reaches.
MAX_HOURS_AHEAD = 24


class Source(enum.StrEnum):
    """Who made a forecast."""

    TIMESTRAL = "timestral"
    BASELINE = "baseline"


class RunKind(enum.StrEnum):
    """Whether a row comes from a live run or from a replay of a past night."""

    LIVE = "live"
    REPLAY = "replay"


class ForecastRunStatus(enum.StrEnum):
    """Where a forecast run stands."""

    RUNNING = "running"
    OK = "ok"
    FAILED = "failed"


class Target(enum.StrEnum):
    """What a forecast row is a forecast of, for one station in one hour."""

    PICKUPS = "pickups"
    RETURNS = "returns"
    BIKES_AVAILABLE = "bikes_available"


class StationState(enum.StrEnum):
    """What a station was at the plan's clock: serving riders, flagged shut, or not reporting."""

    OPEN = "open"
    SHUT = "shut"
    SILENT = "silent"


class DraftRule(enum.StrEnum):
    """The rule that set a station's draft move."""

    MOVE = "move"
    IN_GOOD_RANGE = "in_good_range"
    SHUT = "shut"
    SILENT = "silent"


class Review(enum.StrEnum):
    """What the LLM review did with a station's draft.

    `not_reviewed` is a review that failed or ran out of turns, so the draft was
    published as it was. `not_needed` is a shut or silent station: code set no
    truck and no review ran.
    """

    PENDING = "pending"
    KEPT = "kept"
    CHANGED = "changed"
    NOT_REVIEWED = "not_reviewed"
    NOT_NEEDED = "not_needed"


class Which(enum.StrEnum):
    """Which starting count a `plan_scores` row replays the real day from."""

    AS_IT_WAS = "as_it_was"
    DRAFT = "draft"
    FINAL = "final"
    PERFECT = "perfect"


class AgentRunStatus(enum.StrEnum):
    """How one LLM review run ended."""

    OK = "ok"
    FAILED = "failed"
    TURN_CAP = "turn_cap"


class Task(enum.StrEnum):
    """What one LLM run was asked to do."""

    PLAN_REVIEW = "plan_review"
    ANOMALY_TRIAGE = "anomaly_triage"
    # One station of the hourly job: on the need list, or with trips outside the range.
    STATION = "station"


class Decision(enum.StrEnum):
    """What the LLM submitted for a station's draft."""

    KEEP = "keep"
    CHANGE = "change"


class HourStatus(enum.StrEnum):
    """Where one clock hour of the hourly job stands.

    `missed` is an hour the job could not do: no fresh forecast, or a failure
    before any station run. `why` on the hour row says which.
    """

    RUNNING = "running"
    OK = "ok"
    MISSED = "missed"


class NeedStatus(enum.StrEnum):
    """Why a station has a row in an hour's need list.

    `listed` is a station on the list. The other two are stations the job could
    not judge: no fresh bike count, or no forecast for it.
    """

    LISTED = "listed"
    NO_READING = "no_reading"
    NO_FORECAST = "no_forecast"


class Direction(enum.StrEnum):
    """Which way a truck moves bikes at a station."""

    ADD_BIKES = "add_bikes"
    REMOVE_BIKES = "remove_bikes"


class AnomalyKind(enum.StrEnum):
    """Which side of the forecast's range a station's trips fell on: below it, or above it."""

    QUIET = "quiet"
    SURGE = "surge"


class AnomalyOutcome(enum.StrEnum):
    """Whether an anomaly went to the agent, or was held back (by a cap, say)."""

    SENT = "sent"
    HELD_BACK = "held_back"


class Explained(enum.StrEnum):
    """Whether the agent found a reason for a sent anomaly."""

    EXPLAINED = "explained"
    NOT_EXPLAINED = "not_explained"


class DecisionSource(enum.StrEnum):
    """Who made a station's saved decision: the agent, or code's own move when the agent failed."""

    AGENT = "agent"
    FALLBACK = "fallback"


# The forecast levels a nightly run saves. 0.50 is the middle forecast.
LEVELS = tuple(decimal.Decimal(level) for level in ("0.10", "0.25", "0.50", "0.75", "0.90"))
# Every level a forecast row may hold: Timestral's 21 quantile knots, of which
# `LEVELS` are five. The hourly runs keep all 21 for every target, because their
# readers use the tails (0.01, 0.05, ...): the chance of a station filling or
# emptying, and the anomaly trigger on pick-ups and returns.
KNOTS = tuple(
    decimal.Decimal(level)
    for level in (
        "0.01", "0.05", "0.10", "0.15", "0.20", "0.25", "0.30", "0.35", "0.40", "0.45", "0.50",
        "0.55", "0.60", "0.65", "0.70", "0.75", "0.80", "0.85", "0.90", "0.95", "0.99",
    )
)  # fmt: skip
MIDDLE = decimal.Decimal("0.50")


def _one_of(column: str, values: type[enum.StrEnum], name: str) -> sqlalchemy.CheckConstraint:
    """A CHECK that `column` holds one of the values of `values`."""
    listed = ", ".join(f"'{value}'" for value in values)
    return sqlalchemy.CheckConstraint(f"{column} IN ({listed})", name=name)


def _json() -> sqlalchemy.dialects.postgresql.JSONB:
    """A JSONB column type that saves Python's None as SQL NULL.

    SQLAlchemy's default saves None as the JSON value `null`. That slips past
    NOT NULL, and `WHERE result IS NULL` then finds nothing.
    """
    return sqlalchemy.dialects.postgresql.JSONB(none_as_null=True)


def _hours_ahead_range() -> sqlalchemy.CheckConstraint:
    """A CHECK that `hours_ahead` is 1 to `MAX_HOURS_AHEAD`."""
    return sqlalchemy.CheckConstraint(
        f"hours_ahead BETWEEN 1 AND {MAX_HOURS_AHEAD}", name="hours_ahead_range"
    )


def _forecast_run() -> sqlalchemy.ForeignKey:
    """A foreign key to the forecast run a row belongs to."""
    return sqlalchemy.ForeignKey(f"{SCHEMA}.forecast_runs.forecast_run_id")


def _plan() -> sqlalchemy.ForeignKeyConstraint:
    """A foreign key to one station's plan, which takes both of its key columns."""
    return sqlalchemy.ForeignKeyConstraint(
        ["plan_run_id", "station_id"],
        [f"{SCHEMA}.plans.plan_run_id", f"{SCHEMA}.plans.station_id"],
    )


class ForecastRun(Base):
    """One run of a forecaster: when it ran, on which clock, with which settings."""

    __tablename__ = "forecast_runs"
    __table_args__ = (
        _one_of("source", Source, "source_known"),
        _one_of("run_kind", RunKind, "run_kind_known"),
        _one_of("status", ForecastRunStatus, "status_known"),
        {"schema": SCHEMA},
    )

    forecast_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        primary_key=True
    )
    source: sqlalchemy.orm.Mapped[str]
    # The model's name and size, or the name of the baseline's rule.
    model: sqlalchemy.orm.Mapped[str]
    # Everything needed to run it again the same way.
    settings: sqlalchemy.orm.Mapped[dict[str, Any]] = sqlalchemy.orm.mapped_column(_json())
    as_of: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    run_kind: sqlalchemy.orm.Mapped[str]
    label: sqlalchemy.orm.Mapped[str | None]
    # Wall-clock times of the run itself. In a replay they are far from `as_of`.
    started_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    finished_at: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    status: sqlalchemy.orm.Mapped[str]


class Forecast(Base):
    """One forecast number: one run, station, target, hour and level.

    `source`, `as_of` and `run_kind` are copied from the run, so a reader needs
    no join. `hours_ahead` counts whole hours from the last hour that had ended
    at `as_of`: with `as_of` 00:30, the hour that ends at 01:00 is 1 and the hour
    that ends at 00:00 the next day is 24. `value` is in the target's own unit
    for the whole hour: riders for pickups and returns, bikes at `target_ts` for
    bikes available. It is not a whole number.
    """

    __tablename__ = "forecasts"
    __table_args__ = (
        _one_of("source", Source, "source_known"),
        _one_of("run_kind", RunKind, "run_kind_known"),
        _one_of("target", Target, "target_known"),
        _hours_ahead_range(),
        sqlalchemy.CheckConstraint(
            f"level IN ({', '.join(str(level) for level in KNOTS)})", name="level_known"
        ),
        # With one run an hour: a station's hours, and the newest run at a clock.
        sqlalchemy.Index("ix_forecasts_station_id_target_ts", "station_id", "target_ts"),
        sqlalchemy.Index("ix_forecasts_as_of", "as_of"),
        {"schema": SCHEMA},
    )

    forecast_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        _forecast_run(), primary_key=True
    )
    source: sqlalchemy.orm.Mapped[str]
    as_of: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    run_kind: sqlalchemy.orm.Mapped[str]
    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    target: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(primary_key=True)
    target_ts: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    hours_ahead: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.SmallInteger)
    # An exact decimal, so `level = 0.25` always matches.
    level: sqlalchemy.orm.Mapped[decimal.Decimal] = sqlalchemy.orm.mapped_column(
        sqlalchemy.Numeric(3, 2), primary_key=True
    )
    value: sqlalchemy.orm.Mapped[float]


class ForecastScore(Base):
    """One forecast hour against what really happened, written once the hour is over.

    `middle` is the run's 0.50 level. `actual` is the model-ready count from
    `station_hourly_model` for pickups and returns, and the bike count at
    `target_ts` for bikes available. It is NULL when the hour is hidden or has no
    reading, and `error` is then NULL too. `error` is `middle - actual`: above
    zero means the forecast was too high.
    """

    __tablename__ = "forecast_scores"
    __table_args__ = (
        _one_of("source", Source, "source_known"),
        _one_of("run_kind", RunKind, "run_kind_known"),
        _one_of("target", Target, "target_known"),
        _hours_ahead_range(),
        {"schema": SCHEMA},
    )

    forecast_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        _forecast_run(), primary_key=True
    )
    source: sqlalchemy.orm.Mapped[str]
    as_of: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    run_kind: sqlalchemy.orm.Mapped[str]
    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    target: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(primary_key=True)
    target_ts: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, primary_key=True
    )
    hours_ahead: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.SmallInteger)
    actual: sqlalchemy.orm.Mapped[float | None]
    middle: sqlalchemy.orm.Mapped[float]
    error: sqlalchemy.orm.Mapped[float | None]


class Plan(Base):
    """One station's stocking plan for one day: the draft from code, then the review's result.

    The draft columns are written once by the plan code. `docks` is how many
    bikes the station can hold and `count_at_0130` how many it held at the plan's
    clock; both are NULL when the station gave no fresh count. `target` is the
    06:00 count that turns away the fewest riders on the forecast day,
    `good_low` to `good_high` are the counts within one rider of it, and the two
    `turned_away_*` columns are the forecast riders turned away from the count it
    has and from the target. The two anchors are the targets of a day that drains
    more and of a day that fills more than the middle forecast. A move is bikes
    the truck brings in (above zero) or takes away (below zero); 0 is no truck.
    A shut or silent station has no target, range or anchors.

    The review columns start as `review = 'pending'` (`'not_needed'` for a shut or
    silent station, with `final_move` 0 and a reason from code). The review code
    fills them in. `agent_run_id` names the review run whose result was taken.
    """

    __tablename__ = "plans"
    __table_args__ = (
        _one_of("run_kind", RunKind, "run_kind_known"),
        _one_of("station_state", StationState, "station_state_known"),
        _one_of("draft_rule", DraftRule, "draft_rule_known"),
        _one_of("review", Review, "review_known"),
        {"schema": SCHEMA},
    )

    plan_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(primary_key=True)
    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    run_kind: sqlalchemy.orm.Mapped[str]
    label: sqlalchemy.orm.Mapped[str | None]
    as_of: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    # The Paris day being planned: its riders are the ones the 06:00 count serves.
    plan_date: sqlalchemy.orm.Mapped[datetime.date]
    forecast_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        _forecast_run()
    )
    docks: sqlalchemy.orm.Mapped[int | None]
    count_at_0130: sqlalchemy.orm.Mapped[int | None]
    station_state: sqlalchemy.orm.Mapped[str]
    target: sqlalchemy.orm.Mapped[int | None]
    good_low: sqlalchemy.orm.Mapped[int | None]
    good_high: sqlalchemy.orm.Mapped[int | None]
    turned_away_at_count: sqlalchemy.orm.Mapped[float | None]
    turned_away_at_target: sqlalchemy.orm.Mapped[float | None]
    anchor_drain_more: sqlalchemy.orm.Mapped[int | None]
    anchor_fill_more: sqlalchemy.orm.Mapped[int | None]
    draft_move: sqlalchemy.orm.Mapped[int]
    draft_rule: sqlalchemy.orm.Mapped[str]
    review: sqlalchemy.orm.Mapped[str]
    final_move: sqlalchemy.orm.Mapped[int | None]
    reason: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    # No foreign key: `agent_runs` already points at this table.
    agent_run_id: sqlalchemy.orm.Mapped[uuid.UUID | None]
    published_at: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )


class PlanCurve(Base):
    """One point of a plan's turned-away curve: the forecast day played from one starting count.

    `turned_away` is `no_bike + no_dock`: the riders who would find no bike to
    take and those who would find no free dock. There is one row for every
    `start_count` from 0 to the station's docks. The curve is built from the
    forecast, so it is wrong the same way when the forecast is wrong.
    """

    __tablename__ = "plan_curves"
    __table_args__ = (
        _plan(),
        sqlalchemy.CheckConstraint("start_count >= 0", name="start_count_not_negative"),
        {"schema": SCHEMA},
    )

    plan_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(primary_key=True)
    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    start_count: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        primary_key=True, autoincrement=False
    )
    turned_away: sqlalchemy.orm.Mapped[float]
    no_bike: sqlalchemy.orm.Mapped[float]
    no_dock: sqlalchemy.orm.Mapped[float]


class PlanScore(Base):
    """The real day replayed from one starting count, written once the day has happened.

    `which` names the starting count: the one the station really had at 06:00,
    the draft's, the reviewed plan's, or the best one there was.
    """

    __tablename__ = "plan_scores"
    __table_args__ = (
        _plan(),
        _one_of("which", Which, "which_known"),
        sqlalchemy.CheckConstraint("start_count >= 0", name="start_count_not_negative"),
        {"schema": SCHEMA},
    )

    plan_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(primary_key=True)
    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )
    plan_date: sqlalchemy.orm.Mapped[datetime.date]
    which: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(primary_key=True)
    start_count: sqlalchemy.orm.Mapped[int]
    turned_away: sqlalchemy.orm.Mapped[float]
    no_bike: sqlalchemy.orm.Mapped[float]
    no_dock: sqlalchemy.orm.Mapped[float]


class AgentRun(Base):
    """One LLM run for one station, written when the run ends.

    `task` says what the run was for. A plan review belongs to one station's
    plan. An anomaly triage and a station run of the hourly job have no plan, so
    their `plan_run_id` is NULL and the foreign key to `plans` does not apply.

    `decision`, `move` and `reason` are what a plan review submitted, and are
    NULL when the run failed or ran out of turns. `messages` is everything the
    LLM saw and said, in order. The token counts are the ones the API reported.
    """

    __tablename__ = "agent_runs"
    __table_args__ = (
        _plan(),
        _one_of("run_kind", RunKind, "run_kind_known"),
        _one_of("status", AgentRunStatus, "status_known"),
        _one_of("decision", Decision, "decision_known"),
        _one_of("task", Task, "task_known"),
        sqlalchemy.CheckConstraint(
            f"task <> '{Task.PLAN_REVIEW}' OR plan_run_id IS NOT NULL",
            name="plan_review_has_a_plan",
        ),
        {"schema": SCHEMA},
    )

    agent_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(primary_key=True)
    plan_run_id: sqlalchemy.orm.Mapped[uuid.UUID | None]
    station_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(sqlalchemy.BigInteger)
    run_kind: sqlalchemy.orm.Mapped[str]
    label: sqlalchemy.orm.Mapped[str | None]
    model: sqlalchemy.orm.Mapped[str]
    prompt_version: sqlalchemy.orm.Mapped[str]
    started_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    finished_at: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    turns: sqlalchemy.orm.Mapped[int]
    status: sqlalchemy.orm.Mapped[str]
    decision: sqlalchemy.orm.Mapped[str | None]
    move: sqlalchemy.orm.Mapped[int | None]
    reason: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    error: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    input_tokens: sqlalchemy.orm.Mapped[int | None]
    output_tokens: sqlalchemy.orm.Mapped[int | None]
    # US dollars, to a ten-thousandth of a cent.
    cost_usd: sqlalchemy.orm.Mapped[decimal.Decimal | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.Numeric(12, 6)
    )
    messages: sqlalchemy.orm.Mapped[list[dict[str, Any]]] = sqlalchemy.orm.mapped_column(_json())
    # A row saved without a task is a plan review, the only task there was at first.
    task: sqlalchemy.orm.Mapped[str] = sqlalchemy.orm.mapped_column(server_default=Task.PLAN_REVIEW)
    # The hourly job's clock for a station run; NULL for the other tasks.
    clock: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    # The run's own configuration, as it started: model, reasoning effort, turn cap,
    # prompt version and the tools exactly as sent. NULL for runs saved before it.
    settings: sqlalchemy.orm.Mapped[dict[str, Any] | None] = sqlalchemy.orm.mapped_column(_json())


class ToolCall(Base):
    """One tool call of one review run; `seq` is its place in the run, from 1.

    `result_id` is the id the LLM cites, such as `q3` for a query. A web search
    has several results, so its ids (`w1` to `w10`) sit inside `result`.
    """

    __tablename__ = "tool_calls"
    __table_args__ = ({"schema": SCHEMA},)

    agent_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        sqlalchemy.ForeignKey(f"{SCHEMA}.agent_runs.agent_run_id"), primary_key=True
    )
    seq: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        primary_key=True, autoincrement=False
    )
    tool: sqlalchemy.orm.Mapped[str]
    result_id: sqlalchemy.orm.Mapped[str | None]
    arguments: sqlalchemy.orm.Mapped[dict[str, Any]] = sqlalchemy.orm.mapped_column(_json())
    # The LLM's own phrase for what the call is meant to find out.
    objective: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    ok: sqlalchemy.orm.Mapped[bool]
    error: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    row_count: sqlalchemy.orm.Mapped[int | None]
    duration_ms: sqlalchemy.orm.Mapped[int | None]
    result: sqlalchemy.orm.Mapped[Any] = sqlalchemy.orm.mapped_column(_json(), nullable=True)


def _hour() -> sqlalchemy.ForeignKey:
    """A foreign key to the hour a row belongs to: deleting the hour deletes the row."""
    return sqlalchemy.ForeignKey(f"{SCHEMA}.agent_hours.hour_id", ondelete="CASCADE")


def _station_key() -> sqlalchemy.orm.MappedColumn[int]:
    """A station id that is the second half of a row's key, after `hour_id`."""
    return sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, primary_key=True, autoincrement=False
    )


class AgentHour(Base):
    """One clock hour of the hourly job, for one run set: the live one, or one replay set.

    `clock` is the job's time t: the end of the last whole hour, in UTC. The live
    job has one row per clock, and so does each replay set (`label`), so a replay
    never writes over a live hour. A rerun of the same clock in the same set
    deletes the old row, which deletes its lists and decisions too, and writes a
    new one. `forecast_run_id` is the forecast run the lists were built on.
    `started_at` and `finished_at` are wall-clock times of the job itself.
    """

    __tablename__ = "agent_hours"
    __table_args__ = (
        _one_of("run_kind", RunKind, "run_kind_known"),
        _one_of("status", HourStatus, "status_known"),
        sqlalchemy.CheckConstraint(
            f"(run_kind = '{RunKind.LIVE}' AND label IS NULL)"
            f" OR (run_kind = '{RunKind.REPLAY}' AND label IS NOT NULL)",
            name="label_only_on_replays",
        ),
        {"schema": SCHEMA},
    )

    hour_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(primary_key=True)
    clock: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    run_kind: sqlalchemy.orm.Mapped[str]
    label: sqlalchemy.orm.Mapped[str | None]
    status: sqlalchemy.orm.Mapped[str]
    # Why the hour was missed, or what failed in it.
    why: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    forecast_run_id: sqlalchemy.orm.Mapped[uuid.UUID | None] = sqlalchemy.orm.mapped_column(
        _forecast_run()
    )
    started_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    finished_at: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )


# One row per clock per run set. A live row's label is NULL, and NULLs never clash in
# a plain unique index, so the NULL is read as ''.
sqlalchemy.Index(
    "uq_agent_hours_clock_run_kind_label",
    AgentHour.clock,
    AgentHour.run_kind,
    sqlalchemy.func.coalesce(AgentHour.label, ""),
    unique=True,
)


class Need(Base):
    """One station of an hour's need list: it may fill or empty in the next 3 hours.

    `rank` is the station's place on the list, from 1, by `chance` (the chance it
    fills or empties within the 3 hours) times `riders_expected`, highest first. The
    list is every candidate whose bikes needed is above 0. A station the job could not judge
    (no fresh count, no forecast) has a row with no rank and no move.
    `direction` and `bikes_needed` are code's proposed move, sized by
    `sizing_rule`; `threshold` is the chance a station needed to be listed.
    `by_when` is when the truck must be there, as the planner reads it: `now`,
    or a Paris clock time such as `14:00`. `deadline_ts` is the same moment in
    UTC, the start of that hour (`now` is stored as the clock). `steps` holds,
    per hour ahead, the chances, the forecast levels and the usual riders;
    `state` the station's flags and the hours since its last trip.
    """

    __tablename__ = "needs"
    __table_args__ = (
        _one_of("status", NeedStatus, "status_known"),
        _one_of("direction", Direction, "direction_known"),
        sqlalchemy.CheckConstraint("rank >= 1", name="rank_from_one"),
        sqlalchemy.CheckConstraint(
            f"(status = '{NeedStatus.LISTED}') = (rank IS NOT NULL)", name="rank_only_when_listed"
        ),
        sqlalchemy.CheckConstraint(
            f"status <> '{NeedStatus.LISTED}'"
            " OR (direction IS NOT NULL AND bikes_needed IS NOT NULL AND chance IS NOT NULL)",
            name="listed_has_a_move",
        ),
        sqlalchemy.CheckConstraint("bikes_needed >= 0", name="bikes_needed_not_negative"),
        sqlalchemy.Index("ix_needs_station_id_clock", "station_id", "clock"),
        {"schema": SCHEMA},
    )

    hour_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        _hour(), primary_key=True
    )
    # Copied from the hour, so a reader needs no join.
    clock: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    station_id: sqlalchemy.orm.Mapped[int] = _station_key()
    status: sqlalchemy.orm.Mapped[str]
    rank: sqlalchemy.orm.Mapped[int | None] = sqlalchemy.orm.mapped_column(sqlalchemy.SmallInteger)
    name: sqlalchemy.orm.Mapped[str | None]
    bikes_now: sqlalchemy.orm.Mapped[int | None]
    docks: sqlalchemy.orm.Mapped[int | None]
    direction: sqlalchemy.orm.Mapped[str | None]
    bikes_needed: sqlalchemy.orm.Mapped[int | None]
    by_when: sqlalchemy.orm.Mapped[str | None]
    deadline_ts: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    chance: sqlalchemy.orm.Mapped[float | None]
    riders_expected: sqlalchemy.orm.Mapped[float | None]
    steps: sqlalchemy.orm.Mapped[list[dict[str, Any]] | None] = sqlalchemy.orm.mapped_column(
        _json()
    )
    state: sqlalchemy.orm.Mapped[dict[str, Any] | None] = sqlalchemy.orm.mapped_column(_json())
    threshold: sqlalchemy.orm.Mapped[decimal.Decimal] = sqlalchemy.orm.mapped_column(
        sqlalchemy.Numeric(3, 2)
    )
    sizing_rule: sqlalchemy.orm.Mapped[str]


class Anomaly(Base):
    """One station of an hour whose trips over the last 3 hours left the forecast's range.

    `forecast_run_id` is the run made 3 hours before the clock, whose range was
    used. Trips are pick-ups plus returns over the 3 hours: `trips_real` what
    happened, and the three others the range's bottom, middle and top summed over
    the same hours; the `pickups_*` columns are the same for pick-ups alone.
    `explained` is the agent's verdict, NULL while held back or until its run ends.
    """

    __tablename__ = "anomalies"
    __table_args__ = (
        _one_of("kind", AnomalyKind, "kind_known"),
        _one_of("outcome", AnomalyOutcome, "outcome_known"),
        _one_of("explained", Explained, "explained_known"),
        sqlalchemy.CheckConstraint(
            f"outcome = '{AnomalyOutcome.SENT}' OR explained IS NULL",
            name="held_back_not_explained",
        ),
        sqlalchemy.Index("ix_anomalies_station_id_clock", "station_id", "clock"),
        {"schema": SCHEMA},
    )

    hour_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        _hour(), primary_key=True
    )
    clock: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    station_id: sqlalchemy.orm.Mapped[int] = _station_key()
    kind: sqlalchemy.orm.Mapped[str]
    forecast_run_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        _forecast_run()
    )
    trips_real: sqlalchemy.orm.Mapped[int]
    trips_bottom: sqlalchemy.orm.Mapped[float]
    trips_middle: sqlalchemy.orm.Mapped[float]
    trips_top: sqlalchemy.orm.Mapped[float]
    pickups_real: sqlalchemy.orm.Mapped[int]
    pickups_bottom: sqlalchemy.orm.Mapped[float]
    pickups_middle: sqlalchemy.orm.Mapped[float]
    pickups_top: sqlalchemy.orm.Mapped[float]
    outcome: sqlalchemy.orm.Mapped[str]
    explained: sqlalchemy.orm.Mapped[str | None]


class StationDecision(Base):
    """What was decided for one station in one hour: by the agent, or code's move as a fallback.

    `agent_run_id` is the agent's run, when one was saved. `on_need_list` and
    `anomaly_fired` say why the station was run. `decision` is the agent's
    `keep` or `change` of code's move, and is NULL exactly when the agent failed
    and code's move was saved as it was. `direction`, `bikes_needed`, `by_when`
    and `deadline_ts` are the move that stands, read as in `needs`. `reports` is a
    JSON list of what the agent reported, `[]` when nothing.
    `note_for_next_run` is what the agent left for the station's next run, never
    shown to the operator; NULL when it left none or for a fallback. `saved_at` is
    the wall-clock time the row was written.
    """

    __tablename__ = "decisions"
    __table_args__ = (
        _one_of("source", DecisionSource, "source_known"),
        _one_of("decision", Decision, "decision_known"),
        _one_of("direction", Direction, "direction_known"),
        sqlalchemy.CheckConstraint(
            f"(source = '{DecisionSource.FALLBACK}') = (decision IS NULL)",
            name="fallback_has_no_decision",
        ),
        sqlalchemy.CheckConstraint("bikes_needed >= 0", name="bikes_needed_not_negative"),
        sqlalchemy.Index("ix_decisions_station_id_clock", "station_id", "clock"),
        {"schema": SCHEMA},
    )

    hour_id: sqlalchemy.orm.Mapped[uuid.UUID] = sqlalchemy.orm.mapped_column(
        _hour(), primary_key=True
    )
    clock: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
    station_id: sqlalchemy.orm.Mapped[int] = _station_key()
    source: sqlalchemy.orm.Mapped[str]
    agent_run_id: sqlalchemy.orm.Mapped[uuid.UUID | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.ForeignKey(f"{SCHEMA}.agent_runs.agent_run_id")
    )
    on_need_list: sqlalchemy.orm.Mapped[bool]
    anomaly_fired: sqlalchemy.orm.Mapped[bool]
    decision: sqlalchemy.orm.Mapped[str | None]
    direction: sqlalchemy.orm.Mapped[str | None]
    bikes_needed: sqlalchemy.orm.Mapped[int]
    by_when: sqlalchemy.orm.Mapped[str | None]
    deadline_ts: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    reason: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(sqlalchemy.Text)
    reports: sqlalchemy.orm.Mapped[list[dict[str, Any]]] = sqlalchemy.orm.mapped_column(_json())
    note_for_next_run: sqlalchemy.orm.Mapped[str | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.Text
    )
    saved_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(TIMESTAMPTZ)
