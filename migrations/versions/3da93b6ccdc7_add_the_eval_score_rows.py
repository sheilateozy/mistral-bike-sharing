"""add the eval's score rows: agent.evals, which no role for the agent's SQL may read

The eval job writes one row per score and the activity page reads only these. A row
about one run is keyed by (metric, agent_run_id); every other row by (metric,
run_kind, label, paris_day, clock), where NULL counts as a value (NULLS NOT DISTINCT),
so a live run set's row (label NULL) or a run set's own row (no day) has one key too.
The two keys are partial unique indexes, which the writer's upsert names.

Revision 5d48d6a6f74e set a default privilege that gives `llm_ro` SELECT on every
new table in schema agent. The agent must never see how its moves scored, so this
revision takes that right back on this table by name, if `llm_ro` is still there. Its
parent, 9f1c2e7a4b60, drops that role, so the REVOKE only matters on a database where
the role was kept. No other role for the agent's SQL has a right on schema agent. There is no asof view of this table.

The metric's name is checked by the writer, not here: only move_saves and
day_saves_so_far are tied down, and the other names may change without a migration.
A run's rows go with the run (ON DELETE CASCADE): a score without its run means nothing.

Every statement can run again over itself. Going back drops the table.

Revision ID: 3da93b6ccdc7
Revises: 9f1c2e7a4b60
Create Date: 2026-12-16 12:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op
import sqlalchemy
import sqlalchemy.dialects.postgresql

# Revision identifiers, used by Alembic.
revision: str = "3da93b6ccdc7"
down_revision: str | Sequence[str] | None = "9f1c2e7a4b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "agent"
RUN_KINDS = ("live", "replay")


def _known(column: str, values: tuple[str, ...], name: str) -> sqlalchemy.CheckConstraint:
    """A CHECK that `column` holds one of `values`."""
    listed = ", ".join(f"'{value}'" for value in values)
    return sqlalchemy.CheckConstraint(f"{column} IN ({listed})", name=name)


def upgrade() -> None:
    """Create the table and its two keys, and take the default read of the role for the agent's SQL back."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "evals",
        sqlalchemy.Column(
            "eval_id", sqlalchemy.BigInteger(), sqlalchemy.Identity(always=True), nullable=False
        ),
        sqlalchemy.Column("metric", sqlalchemy.String(), nullable=False),
        sqlalchemy.Column("agent_run_id", sqlalchemy.Uuid(), nullable=True),
        sqlalchemy.Column("run_kind", sqlalchemy.String(), nullable=False),
        sqlalchemy.Column("label", sqlalchemy.String(), nullable=True),
        sqlalchemy.Column("paris_day", sqlalchemy.Date(), nullable=True),
        sqlalchemy.Column("clock", sqlalchemy.DateTime(timezone=True), nullable=True),
        sqlalchemy.Column("value", sqlalchemy.Numeric(), nullable=True),
        sqlalchemy.Column(
            "details", sqlalchemy.dialects.postgresql.JSONB(none_as_null=True), nullable=True
        ),
        sqlalchemy.Column("judged_by", sqlalchemy.String(), nullable=True),
        sqlalchemy.Column(
            "created_at",
            sqlalchemy.DateTime(timezone=True),
            server_default=sqlalchemy.func.now(),
            nullable=False,
        ),
        sqlalchemy.CheckConstraint("metric <> ''", name="metric_not_empty"),
        _known("run_kind", RUN_KINDS, "run_kind_known"),
        sqlalchemy.ForeignKeyConstraint(
            ["agent_run_id"], [f"{SCHEMA}.agent_runs.agent_run_id"], ondelete="CASCADE"
        ),
        sqlalchemy.PrimaryKeyConstraint("eval_id"),
        schema=SCHEMA,
        if_not_exists=True,
    )
    op.create_index(
        "evals_run_key",
        "evals",
        ["metric", "agent_run_id"],
        unique=True,
        schema=SCHEMA,
        if_not_exists=True,
        postgresql_where=sqlalchemy.text("agent_run_id IS NOT NULL"),
    )
    op.create_index(
        "evals_set_key",
        "evals",
        ["metric", "run_kind", "label", "paris_day", "clock"],
        unique=True,
        schema=SCHEMA,
        if_not_exists=True,
        postgresql_where=sqlalchemy.text("agent_run_id IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    # 5d48d6a6f74e's default privilege gave llm_ro SELECT on this new table: take it back.
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'llm_ro') THEN
            REVOKE ALL ON agent.evals FROM llm_ro;
          END IF;
        END $$
        """
    )


def downgrade() -> None:
    """Drop the table, its keys and its rights."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table("evals", schema=SCHEMA, if_exists=True)
