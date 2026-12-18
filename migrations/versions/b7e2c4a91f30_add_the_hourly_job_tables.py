"""add the hourly job's tables

Each clock hour t a job works out, for its stations, a need list (up to 5
stations that may fill or empty in the next 3 hours, with code's proposed move)
and an anomaly list (stations whose trips over the last 3 hours left the
forecast's range). It runs the agent once per listed station and saves what was
decided. This revision adds four tables to schema `agent` for that:

- `agent_hours`: one row per clock per run set (the live job, or one replay set
  by its `label`). A unique index on `(clock, run_kind, coalesce(label, ''))`
  keeps it to one, so a replay never writes over a live hour. A rerun of a clock
  deletes the old hour row and writes a new one.
- `needs`, `anomalies`, `decisions`: one row per hour and station. Each points
  at its hour with ON DELETE CASCADE, so deleting an hour row clears the rows of
  that run, and a rerun leaves nothing of the old one behind.

And two changes to the agent's run tables:

- `agent_runs` gets `clock`, the job's clock for a station run (NULL for the
  older tasks), and `settings`, the run's own configuration as JSON (model,
  reasoning effort, turn cap, prompt version and the tools exactly as sent; NULL
  for runs saved before it). Its task CHECK allows `station`.
- `tool_calls.explanation` is renamed `objective`: every tool now gives one.

The value lists in the CHECKs are written out here, not imported, so this file
keeps meaning the same thing when the application changes.

Additive except for the rename, which is a catalog change and rewrites no row.
The new tables wait for no lock a writer holds. The task CHECK is dropped and
made again, which scans `agent_runs` (one row per agent run) under a short lock.
The lock timeout makes each step give up rather than queue behind a reader.

Every statement can run again over itself, so this revision is safe to re-apply.

Going back drops the four tables with their rows, renames the column back and
restores the old task CHECK. It is refused while a run with task `station`
exists: the old CHECK fails on it, and the whole downgrade is rolled back.
Delete or move those runs first.

Revision ID: b7e2c4a91f30
Revises: d4628aaecff8
Create Date: 2026-12-14 15:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op
import sqlalchemy as sa
import sqlalchemy.dialects.postgresql as postgresql

# Revision identifiers, used by Alembic.
revision: str = "b7e2c4a91f30"
down_revision: str | Sequence[str] | None = "d4628aaecff8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TASK_CHECK = "ck_agent_runs_task_known"
OLD_TASKS = "task IN ('plan_review', 'anomaly_triage')"
NEW_TASKS = "task IN ('plan_review', 'anomaly_triage', 'station')"
# Table -> its (station_id, clock) index. The names match `velib.agent.tables`.
LISTS = {
    "needs": "ix_needs_station_id_clock",
    "anomalies": "ix_anomalies_station_id_clock",
    "decisions": "ix_decisions_station_id_clock",
}


def _rename_tool_call_column(old: str, new: str) -> str:
    """SQL that renames a column of `agent.tool_calls`, and does nothing once it is renamed."""
    return f"""
        DO $$ BEGIN
          IF EXISTS (
            SELECT FROM information_schema.columns
            WHERE table_schema = 'agent' AND table_name = 'tool_calls' AND column_name = '{old}'
          ) THEN
            ALTER TABLE agent.tool_calls RENAME COLUMN {old} TO {new};
          END IF;
        END $$
        """


def _hour_key(table: str) -> list[sa.schema.SchemaItem]:
    """The columns and constraints every per-hour table starts with."""
    return [
        sa.Column("hour_id", sa.Uuid(), nullable=False),
        sa.Column("clock", sa.DateTime(timezone=True), nullable=False),
        sa.Column("station_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.ForeignKeyConstraint(
            ["hour_id"],
            ["agent.agent_hours.hour_id"],
            name=op.f(f"fk_{table}_hour_id_agent_hours"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("hour_id", "station_id", name=op.f(f"pk_{table}")),
    ]


def upgrade() -> None:
    """Add the four tables, the run clock, the `station` task and the renamed column."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "agent_hours",
        sa.Column("hour_id", sa.Uuid(), nullable=False),
        sa.Column("clock", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("why", sa.Text(), nullable=True),
        sa.Column("forecast_run_id", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "run_kind IN ('live', 'replay')", name=op.f("ck_agent_hours_run_kind_known")
        ),
        sa.CheckConstraint(
            "status IN ('running', 'ok', 'missed')", name=op.f("ck_agent_hours_status_known")
        ),
        sa.CheckConstraint(
            "(run_kind = 'live' AND label IS NULL) OR (run_kind = 'replay' AND label IS NOT NULL)",
            name=op.f("ck_agent_hours_label_only_on_replays"),
        ),
        sa.ForeignKeyConstraint(
            ["forecast_run_id"],
            ["agent.forecast_runs.forecast_run_id"],
            name=op.f("fk_agent_hours_forecast_run_id_forecast_runs"),
        ),
        sa.PrimaryKeyConstraint("hour_id", name=op.f("pk_agent_hours")),
        schema="agent",
        if_not_exists=True,
    )
    op.create_index(
        "uq_agent_hours_clock_run_kind_label",
        "agent_hours",
        ["clock", "run_kind", sa.text("coalesce(label, '')")],
        unique=True,
        schema="agent",
        if_not_exists=True,
    )
    op.create_table(
        "needs",
        *_hour_key("needs"),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("rank", sa.SmallInteger(), nullable=True),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("bikes_now", sa.Integer(), nullable=True),
        sa.Column("docks", sa.Integer(), nullable=True),
        sa.Column("direction", sa.String(), nullable=True),
        sa.Column("bikes_needed", sa.Integer(), nullable=True),
        sa.Column("by_when", sa.String(), nullable=True),
        sa.Column("deadline_ts", sa.DateTime(timezone=True), nullable=True),
        sa.Column("chance", sa.Double(), nullable=True),
        sa.Column("riders_expected", sa.Double(), nullable=True),
        sa.Column("steps", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("state", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("threshold", sa.Numeric(3, 2), nullable=False),
        sa.Column("sizing_rule", sa.String(), nullable=False),
        sa.CheckConstraint(
            "status IN ('listed', 'no_reading', 'no_forecast')",
            name=op.f("ck_needs_status_known"),
        ),
        sa.CheckConstraint(
            "direction IN ('add_bikes', 'remove_bikes')", name=op.f("ck_needs_direction_known")
        ),
        sa.CheckConstraint("rank BETWEEN 1 AND 5", name=op.f("ck_needs_rank_range")),
        sa.CheckConstraint(
            "(status = 'listed') = (rank IS NOT NULL)", name=op.f("ck_needs_rank_only_when_listed")
        ),
        sa.CheckConstraint(
            "status <> 'listed'"
            " OR (direction IS NOT NULL AND bikes_needed IS NOT NULL AND chance IS NOT NULL)",
            name=op.f("ck_needs_listed_has_a_move"),
        ),
        sa.CheckConstraint("bikes_needed >= 0", name=op.f("ck_needs_bikes_needed_not_negative")),
        schema="agent",
        if_not_exists=True,
    )
    op.create_table(
        "anomalies",
        *_hour_key("anomalies"),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("forecast_run_id", sa.Uuid(), nullable=False),
        sa.Column("trips_real", sa.Integer(), nullable=False),
        sa.Column("trips_bottom", sa.Double(), nullable=False),
        sa.Column("trips_middle", sa.Double(), nullable=False),
        sa.Column("trips_top", sa.Double(), nullable=False),
        sa.Column("pickups_real", sa.Integer(), nullable=False),
        sa.Column("pickups_bottom", sa.Double(), nullable=False),
        sa.Column("pickups_middle", sa.Double(), nullable=False),
        sa.Column("pickups_top", sa.Double(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("explained", sa.String(), nullable=True),
        sa.CheckConstraint("kind IN ('quiet', 'surge')", name=op.f("ck_anomalies_kind_known")),
        sa.CheckConstraint(
            "outcome IN ('sent', 'held_back')", name=op.f("ck_anomalies_outcome_known")
        ),
        sa.CheckConstraint(
            "explained IN ('explained', 'not_explained')",
            name=op.f("ck_anomalies_explained_known"),
        ),
        sa.CheckConstraint(
            "outcome = 'sent' OR explained IS NULL",
            name=op.f("ck_anomalies_held_back_not_explained"),
        ),
        sa.ForeignKeyConstraint(
            ["forecast_run_id"],
            ["agent.forecast_runs.forecast_run_id"],
            name=op.f("fk_anomalies_forecast_run_id_forecast_runs"),
        ),
        schema="agent",
        if_not_exists=True,
    )
    op.create_table(
        "decisions",
        *_hour_key("decisions"),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("agent_run_id", sa.Uuid(), nullable=True),
        sa.Column("on_need_list", sa.Boolean(), nullable=False),
        sa.Column("anomaly_fired", sa.Boolean(), nullable=False),
        sa.Column("decision", sa.String(), nullable=True),
        sa.Column("direction", sa.String(), nullable=True),
        sa.Column("bikes_needed", sa.Integer(), nullable=False),
        sa.Column("by_when", sa.String(), nullable=True),
        sa.Column("deadline_ts", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("reports", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("note_for_next_run", sa.Text(), nullable=True),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "source IN ('agent', 'fallback')", name=op.f("ck_decisions_source_known")
        ),
        sa.CheckConstraint(
            "decision IN ('keep', 'change')", name=op.f("ck_decisions_decision_known")
        ),
        sa.CheckConstraint(
            "direction IN ('add_bikes', 'remove_bikes')",
            name=op.f("ck_decisions_direction_known"),
        ),
        sa.CheckConstraint(
            "(source = 'fallback') = (decision IS NULL)",
            name=op.f("ck_decisions_fallback_has_no_decision"),
        ),
        sa.CheckConstraint(
            "bikes_needed >= 0", name=op.f("ck_decisions_bikes_needed_not_negative")
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent.agent_runs.agent_run_id"],
            name=op.f("fk_decisions_agent_run_id_agent_runs"),
        ),
        schema="agent",
        if_not_exists=True,
    )
    for table, index in LISTS.items():
        op.create_index(index, table, ["station_id", "clock"], schema="agent", if_not_exists=True)
    op.add_column(
        "agent_runs",
        sa.Column("clock", sa.DateTime(timezone=True), nullable=True),
        schema="agent",
        if_not_exists=True,
    )
    op.add_column(
        "agent_runs",
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema="agent",
        if_not_exists=True,
    )
    op.drop_constraint(op.f(TASK_CHECK), "agent_runs", schema="agent", type_="check")
    op.create_check_constraint(op.f(TASK_CHECK), "agent_runs", NEW_TASKS, schema="agent")
    op.execute(_rename_tool_call_column("explanation", "objective"))


def downgrade() -> None:
    """Drop the four tables, the run clock and settings, and put the old task CHECK and column name back."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_rename_tool_call_column("objective", "explanation"))
    op.drop_constraint(op.f(TASK_CHECK), "agent_runs", schema="agent", type_="check")
    # Refused while a station run exists (see the docstring).
    op.create_check_constraint(op.f(TASK_CHECK), "agent_runs", OLD_TASKS, schema="agent")
    op.drop_column("agent_runs", "settings", schema="agent")
    op.drop_column("agent_runs", "clock", schema="agent")
    for table in (*LISTS, "agent_hours"):
        op.drop_table(table, schema="agent")
