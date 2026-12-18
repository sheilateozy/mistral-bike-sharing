"""agent runs get a task

The agent harness now does two tasks: it reviews a station's draft plan, and it
triages a station whose real numbers sit far outside the forecast's range. So
`agent.agent_runs` gets a `task` column, and `plan_run_id` may be NULL, because
a triage run has no plan. A plan review must still name its plan. Additive: no
row is rewritten and every existing row becomes a plan review.

Revision ID: 3ef84ff0b581
Revises: 8a3eed4069b1
Create Date: 2026-12-14 09:40:00.000000
"""

from collections.abc import Sequence

import alembic.op as op
import sqlalchemy as sa

# Revision identifiers, used by Alembic.
revision: str = "3ef84ff0b581"
down_revision: str | Sequence[str] | None = "8a3eed4069b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply this revision's schema change."""
    # Each statement below takes a short lock on agent_runs only. A column with a constant
    # default is added without rewriting the table. The two CHECKs scan the table, which
    # holds a row per review. If a lock is ever held, give up after 5 seconds.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "agent_runs",
        sa.Column("task", sa.String(), server_default="plan_review", nullable=False),
        schema="agent",
    )
    op.alter_column(
        "agent_runs", "plan_run_id", existing_type=sa.Uuid(), nullable=True, schema="agent"
    )
    op.create_check_constraint(
        op.f("ck_agent_runs_task_known"),
        "agent_runs",
        "task IN ('plan_review', 'anomaly_triage')",
        schema="agent",
    )
    op.create_check_constraint(
        op.f("ck_agent_runs_plan_review_has_a_plan"),
        "agent_runs",
        "task <> 'plan_review' OR plan_run_id IS NOT NULL",
        schema="agent",
    )


def downgrade() -> None:
    """Undo this revision's schema change."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint(
        op.f("ck_agent_runs_plan_review_has_a_plan"), "agent_runs", schema="agent", type_="check"
    )
    op.drop_constraint(
        op.f("ck_agent_runs_task_known"), "agent_runs", schema="agent", type_="check"
    )
    # Refused while a run with no plan exists: such rows (triage runs) are not deleted
    # here, so delete or move them first.
    op.alter_column(
        "agent_runs", "plan_run_id", existing_type=sa.Uuid(), nullable=False, schema="agent"
    )
    op.drop_column("agent_runs", "task", schema="agent")
