"""let the need list rank past five

The need list is now every candidate whose bikes needed is above 0, with no limit
on its length: with ten stations it can hold ten. `agent.needs` refused a rank
above 5 (`rank_range`), so an hour with six listed stations could not be saved.
That check becomes `rank >= 1`.

Every statement can run again over itself. Going back puts `rank_range` back; it
fails while a saved hour has a rank above 5, rather than lose that hour's list.

Revision ID: f3c9a2b7d104
Revises: adeb005ed167
Create Date: 2026-12-15 18:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "f3c9a2b7d104"
down_revision: str | Sequence[str] | None = "adeb005ed167"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """A rank from 1, with no top."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_rank_range")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_rank_from_one")
    op.execute("ALTER TABLE agent.needs ADD CONSTRAINT ck_needs_rank_from_one CHECK (rank >= 1)")


def downgrade() -> None:
    """A rank of 1 to 5 again; fails while a saved rank is above 5."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_rank_from_one")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_rank_range")
    op.execute(
        "ALTER TABLE agent.needs ADD CONSTRAINT ck_needs_rank_range CHECK (rank BETWEEN 1 AND 5)"
    )
