"""add the agent schema and its tables

A new Postgres schema, `agent`, with the eight tables the nightly agent writes:
forecast runs and their forecasts and scores, the stocking plans with their
curves and scores, and the LLM review runs with their tool calls. Additive only:
nothing in the default schema is touched. The value lists in the CHECK
constraints are written out here, not imported from the application, so this
file keeps meaning the same thing when the application changes.

Revision ID: 8a3eed4069b1
Revises: c105ed40a7b2
Create Date: 2026-12-14 00:11:18.663557
"""

from collections.abc import Sequence

import alembic.op as op
import sqlalchemy as sa
import sqlalchemy.dialects.postgresql as postgresql

# Revision identifiers, used by Alembic.
revision: str = "8a3eed4069b1"
down_revision: str | Sequence[str] | None = "c105ed40a7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply this revision's schema change."""
    # Creating a new schema and new tables waits for no lock a writer holds. If that is
    # ever wrong, give up after 5 seconds instead of queueing in front of the collector.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(sa.schema.CreateSchema("agent"))
    op.create_table(
        "forecast_runs",
        sa.Column("forecast_run_id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.CheckConstraint(
            "run_kind IN ('live', 'replay')", name=op.f("ck_forecast_runs_run_kind_known")
        ),
        sa.CheckConstraint(
            "source IN ('timestral', 'baseline')", name=op.f("ck_forecast_runs_source_known")
        ),
        sa.CheckConstraint(
            "status IN ('running', 'ok', 'failed')", name=op.f("ck_forecast_runs_status_known")
        ),
        sa.PrimaryKeyConstraint("forecast_run_id", name=op.f("pk_forecast_runs")),
        schema="agent",
    )
    op.create_table(
        "forecast_scores",
        sa.Column("forecast_run_id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_kind", sa.String(), nullable=False),
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("target_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hours_ahead", sa.SmallInteger(), nullable=False),
        sa.Column("actual", sa.Double(), nullable=True),
        sa.Column("middle", sa.Double(), nullable=False),
        sa.Column("error", sa.Double(), nullable=True),
        sa.CheckConstraint(
            "run_kind IN ('live', 'replay')", name=op.f("ck_forecast_scores_run_kind_known")
        ),
        sa.CheckConstraint(
            "source IN ('timestral', 'baseline')", name=op.f("ck_forecast_scores_source_known")
        ),
        sa.CheckConstraint(
            "target IN ('pickups', 'returns', 'bikes_available')",
            name=op.f("ck_forecast_scores_target_known"),
        ),
        sa.CheckConstraint(
            "hours_ahead BETWEEN 1 AND 24", name=op.f("ck_forecast_scores_hours_ahead_range")
        ),
        sa.ForeignKeyConstraint(
            ["forecast_run_id"],
            ["agent.forecast_runs.forecast_run_id"],
            name=op.f("fk_forecast_scores_forecast_run_id_forecast_runs"),
        ),
        sa.PrimaryKeyConstraint(
            "forecast_run_id", "station_id", "target", "target_ts", name=op.f("pk_forecast_scores")
        ),
        schema="agent",
    )
    op.create_table(
        "forecasts",
        sa.Column("forecast_run_id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_kind", sa.String(), nullable=False),
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("target_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hours_ahead", sa.SmallInteger(), nullable=False),
        sa.Column("level", sa.Numeric(precision=3, scale=2), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.CheckConstraint(
            "run_kind IN ('live', 'replay')", name=op.f("ck_forecasts_run_kind_known")
        ),
        sa.CheckConstraint(
            "source IN ('timestral', 'baseline')", name=op.f("ck_forecasts_source_known")
        ),
        sa.CheckConstraint(
            "target IN ('pickups', 'returns', 'bikes_available')",
            name=op.f("ck_forecasts_target_known"),
        ),
        sa.CheckConstraint(
            "hours_ahead BETWEEN 1 AND 24", name=op.f("ck_forecasts_hours_ahead_range")
        ),
        sa.CheckConstraint(
            "level IN (0.10, 0.25, 0.50, 0.75, 0.90)", name=op.f("ck_forecasts_level_known")
        ),
        sa.ForeignKeyConstraint(
            ["forecast_run_id"],
            ["agent.forecast_runs.forecast_run_id"],
            name=op.f("fk_forecasts_forecast_run_id_forecast_runs"),
        ),
        sa.PrimaryKeyConstraint(
            "forecast_run_id",
            "station_id",
            "target",
            "target_ts",
            "level",
            name=op.f("pk_forecasts"),
        ),
        schema="agent",
    )
    op.create_table(
        "plans",
        sa.Column("plan_run_id", sa.Uuid(), nullable=False),
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("run_kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("plan_date", sa.Date(), nullable=False),
        sa.Column("forecast_run_id", sa.Uuid(), nullable=False),
        sa.Column("docks", sa.Integer(), nullable=True),
        sa.Column("count_at_0130", sa.Integer(), nullable=True),
        sa.Column("station_state", sa.String(), nullable=False),
        sa.Column("target", sa.Integer(), nullable=True),
        sa.Column("good_low", sa.Integer(), nullable=True),
        sa.Column("good_high", sa.Integer(), nullable=True),
        sa.Column("turned_away_at_count", sa.Double(), nullable=True),
        sa.Column("turned_away_at_target", sa.Double(), nullable=True),
        sa.Column("anchor_drain_more", sa.Integer(), nullable=True),
        sa.Column("anchor_fill_more", sa.Integer(), nullable=True),
        sa.Column("draft_move", sa.Integer(), nullable=False),
        sa.Column("draft_rule", sa.String(), nullable=False),
        sa.Column("review", sa.String(), nullable=False),
        sa.Column("final_move", sa.Integer(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("agent_run_id", sa.Uuid(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "draft_rule IN ('move', 'in_good_range', 'shut', 'silent')",
            name=op.f("ck_plans_draft_rule_known"),
        ),
        sa.CheckConstraint(
            "review IN ('pending', 'kept', 'changed', 'not_reviewed', 'not_needed')",
            name=op.f("ck_plans_review_known"),
        ),
        sa.CheckConstraint("run_kind IN ('live', 'replay')", name=op.f("ck_plans_run_kind_known")),
        sa.CheckConstraint(
            "station_state IN ('open', 'shut', 'silent')", name=op.f("ck_plans_station_state_known")
        ),
        sa.ForeignKeyConstraint(
            ["forecast_run_id"],
            ["agent.forecast_runs.forecast_run_id"],
            name=op.f("fk_plans_forecast_run_id_forecast_runs"),
        ),
        sa.PrimaryKeyConstraint("plan_run_id", "station_id", name=op.f("pk_plans")),
        schema="agent",
    )
    op.create_table(
        "agent_runs",
        sa.Column("agent_run_id", sa.Uuid(), nullable=False),
        sa.Column("plan_run_id", sa.Uuid(), nullable=False),
        sa.Column("station_id", sa.BigInteger(), nullable=False),
        sa.Column("run_kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("prompt_version", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("turns", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("decision", sa.String(), nullable=True),
        sa.Column("move", sa.Integer(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("messages", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "decision IN ('keep', 'change')", name=op.f("ck_agent_runs_decision_known")
        ),
        sa.CheckConstraint(
            "run_kind IN ('live', 'replay')", name=op.f("ck_agent_runs_run_kind_known")
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'failed', 'turn_cap')", name=op.f("ck_agent_runs_status_known")
        ),
        sa.ForeignKeyConstraint(
            ["plan_run_id", "station_id"],
            ["agent.plans.plan_run_id", "agent.plans.station_id"],
            name=op.f("fk_agent_runs_plan_run_id_plans"),
        ),
        sa.PrimaryKeyConstraint("agent_run_id", name=op.f("pk_agent_runs")),
        schema="agent",
    )
    op.create_table(
        "plan_curves",
        sa.Column("plan_run_id", sa.Uuid(), nullable=False),
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("start_count", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("turned_away", sa.Double(), nullable=False),
        sa.Column("no_bike", sa.Double(), nullable=False),
        sa.Column("no_dock", sa.Double(), nullable=False),
        sa.CheckConstraint(
            "start_count >= 0", name=op.f("ck_plan_curves_start_count_not_negative")
        ),
        sa.ForeignKeyConstraint(
            ["plan_run_id", "station_id"],
            ["agent.plans.plan_run_id", "agent.plans.station_id"],
            name=op.f("fk_plan_curves_plan_run_id_plans"),
        ),
        sa.PrimaryKeyConstraint(
            "plan_run_id", "station_id", "start_count", name=op.f("pk_plan_curves")
        ),
        schema="agent",
    )
    op.create_table(
        "plan_scores",
        sa.Column("plan_run_id", sa.Uuid(), nullable=False),
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("plan_date", sa.Date(), nullable=False),
        sa.Column("which", sa.String(), nullable=False),
        sa.Column("start_count", sa.Integer(), nullable=False),
        sa.Column("turned_away", sa.Double(), nullable=False),
        sa.Column("no_bike", sa.Double(), nullable=False),
        sa.Column("no_dock", sa.Double(), nullable=False),
        sa.CheckConstraint(
            "which IN ('as_it_was', 'draft', 'final', 'perfect')",
            name=op.f("ck_plan_scores_which_known"),
        ),
        sa.CheckConstraint(
            "start_count >= 0", name=op.f("ck_plan_scores_start_count_not_negative")
        ),
        sa.ForeignKeyConstraint(
            ["plan_run_id", "station_id"],
            ["agent.plans.plan_run_id", "agent.plans.station_id"],
            name=op.f("fk_plan_scores_plan_run_id_plans"),
        ),
        sa.PrimaryKeyConstraint("plan_run_id", "station_id", "which", name=op.f("pk_plan_scores")),
        schema="agent",
    )
    op.create_table(
        "tool_calls",
        sa.Column("agent_run_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("tool", sa.String(), nullable=False),
        sa.Column("result_id", sa.String(), nullable=True),
        sa.Column("arguments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent.agent_runs.agent_run_id"],
            name=op.f("fk_tool_calls_agent_run_id_agent_runs"),
        ),
        sa.PrimaryKeyConstraint("agent_run_id", "seq", name=op.f("pk_tool_calls")),
        schema="agent",
    )


def downgrade() -> None:
    """Undo this revision's schema change."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Children before the tables they point at.
    op.drop_table("tool_calls", schema="agent")
    op.drop_table("plan_scores", schema="agent")
    op.drop_table("plan_curves", schema="agent")
    op.drop_table("agent_runs", schema="agent")
    op.drop_table("plans", schema="agent")
    op.drop_table("forecasts", schema="agent")
    op.drop_table("forecast_scores", schema="agent")
    op.drop_table("forecast_runs", schema="agent")
    # No CASCADE: if anything else was put in the schema, stop here and leave it alone.
    op.execute(sa.schema.DropSchema("agent"))
