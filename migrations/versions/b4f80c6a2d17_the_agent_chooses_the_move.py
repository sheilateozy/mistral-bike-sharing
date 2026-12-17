"""the agent chooses the move

Until 17 December 2026 code proposed a move and the agent kept or changed it. Now the
agent chooses the move itself, and a run that fails moves no bikes. So:

- a listed row of `agent.needs` no longer holds a move or the rule that sized it. It
  holds `turned_away`, the riders the forecast turns away there if no bikes move, which
  now lists and ranks the stations (`listed_has_a_move` becomes `listed_has_its_order`;
  `sizing_rule` and `threshold` may be NULL);
- an agent's row of `agent.decisions` no longer says "keep" or "change"
  (`fallback_has_no_decision` becomes `failed_has_no_decision`);
- the source of a failed run's row is "failed", not "fallback", on saved rows too.

The columns stay: the hours run before this keep the moves they were given. Every
statement can run again over itself. Going back fails while an hour run after this is
saved, rather than make up a move for it.

Revision ID: b4f80c6a2d17
Revises: a7d35c1e9f48
Create Date: 2026-12-17 08:30:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "b4f80c6a2d17"
down_revision: str | Sequence[str] | None = "a7d35c1e9f48"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """A listed station has no move, and a failed run is called failed."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE agent.needs ADD COLUMN IF NOT EXISTS turned_away DOUBLE PRECISION")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_listed_has_a_move")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_listed_has_its_order")
    op.execute(
        "ALTER TABLE agent.needs ADD CONSTRAINT ck_needs_listed_has_its_order CHECK "
        "(status <> 'listed' OR turned_away IS NOT NULL OR direction IS NOT NULL)"
    )
    op.execute("ALTER TABLE agent.needs ALTER COLUMN sizing_rule DROP NOT NULL")
    op.execute("ALTER TABLE agent.needs ALTER COLUMN threshold DROP NOT NULL")
    _drop_decision_checks()
    op.execute("UPDATE agent.decisions SET source = 'failed' WHERE source = 'fallback'")
    op.execute(
        "ALTER TABLE agent.decisions ADD CONSTRAINT ck_decisions_source_known CHECK "
        "(source IN ('agent', 'failed'))"
    )
    op.execute(
        "ALTER TABLE agent.decisions ADD CONSTRAINT ck_decisions_failed_has_no_decision CHECK "
        "(source <> 'failed' OR decision IS NULL)"
    )


def downgrade() -> None:
    """A listed station has a move again; fails while a saved one has none."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_listed_has_its_order")
    op.execute("ALTER TABLE agent.needs DROP CONSTRAINT IF EXISTS ck_needs_listed_has_a_move")
    op.execute(
        "ALTER TABLE agent.needs ADD CONSTRAINT ck_needs_listed_has_a_move CHECK "
        "(status <> 'listed' OR (direction IS NOT NULL AND bikes_needed IS NOT NULL "
        "AND chance IS NOT NULL))"
    )
    op.execute("ALTER TABLE agent.needs ALTER COLUMN sizing_rule SET NOT NULL")
    op.execute("ALTER TABLE agent.needs ALTER COLUMN threshold SET NOT NULL")
    op.execute("ALTER TABLE agent.needs DROP COLUMN IF EXISTS turned_away")
    _drop_decision_checks()
    op.execute("UPDATE agent.decisions SET source = 'fallback' WHERE source = 'failed'")
    op.execute(
        "ALTER TABLE agent.decisions ADD CONSTRAINT ck_decisions_source_known CHECK "
        "(source IN ('agent', 'fallback'))"
    )
    op.execute(
        "ALTER TABLE agent.decisions ADD CONSTRAINT ck_decisions_fallback_has_no_decision CHECK "
        "((source = 'fallback') = (decision IS NULL))"
    )


def _drop_decision_checks() -> None:
    """Take away every check on a decision's source, the old ones and the new ones."""
    for name in ("source_known", "fallback_has_no_decision", "failed_has_no_decision"):
        op.execute(f"ALTER TABLE agent.decisions DROP CONSTRAINT IF EXISTS ck_decisions_{name}")
