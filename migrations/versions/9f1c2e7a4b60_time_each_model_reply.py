"""time each model reply

`agent.agent_runs` gets `reply_seconds`, a list of numbers (`double precision[]`):
how long each model reply took to come, in seconds, in reply order, one per turn.
It sits apart from `messages` because the judges read the messages. Runs saved
before this revision keep NULL; a run that got no reply saves an empty list.

Adding a column with no default rewrites nothing, so the lock it takes is short.
No view of schema `asof` reads `agent_runs`, so no login of the agent can see it.
Every statement can run again over itself.

Revision ID: 9f1c2e7a4b60
Revises: 4e7b65011bee
Create Date: 2026-12-16 21:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "9f1c2e7a4b60"
down_revision: str | Sequence[str] | None = "4e7b65011bee"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the reply times."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE agent.agent_runs ADD COLUMN IF NOT EXISTS reply_seconds double precision[]"
    )


def downgrade() -> None:
    """Drop the reply times, and with them every run's saved times."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE agent.agent_runs DROP COLUMN IF EXISTS reply_seconds")
