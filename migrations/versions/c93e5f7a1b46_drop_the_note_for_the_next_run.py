"""drop the note for the next run

The agent no longer leaves a note for the station's next run: runs searched as much with
one as without, and wrong facts were carried from note to note. So `agent.decisions` loses
`note_for_next_run`, and the view `asof.decisions`, which shows it, is made again without it.

The saved notes are lost. Each saved run's messages still hold the note it read and wrote.

Dropping a column takes a short lock on the table and rewrites nothing. Run this after the
activity page that no longer reads the column is live.

Revision ID: c93e5f7a1b46
Revises: b4f80c6a2d17
Create Date: 2026-12-17 22:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# ruff: noqa: S608 - every statement is built from the fixed names in this file

# Revision identifiers, used by Alembic.
revision: str = "c93e5f7a1b46"
down_revision: str | Sequence[str] | None = "b4f80c6a2d17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CLOCK = "current_setting('velib.as_of')::timestamptz"


def _make_view(last_columns: str) -> None:
    """`asof.decisions` again, ending with `last_columns`.

    No role is granted it: a7d35c1e9f48 took it from the last one that could read it.
    """
    op.execute("DROP VIEW IF EXISTS asof.decisions")
    op.execute(f"""
CREATE VIEW asof.decisions
WITH (security_barrier = true, security_invoker = false) AS
SELECT decision.clock,
       decision.station_id,
       decision.source,
       decision.on_need_list,
       decision.anomaly_fired,
       decision.decision,
       decision.direction,
       decision.bikes_needed,
       decision.by_when,
       decision.deadline_ts,
       decision.reason,
       {last_columns}
FROM agent.decisions AS decision
WHERE decision.clock < {CLOCK}
  AND decision.hour_id = (
    SELECT hour.hour_id
    FROM agent.agent_hours AS hour
    WHERE hour.clock = decision.clock AND hour.status IN ('ok')
    ORDER BY hour.run_kind = 'live' DESC, hour.started_at DESC, hour.hour_id
    LIMIT 1
)
""")


def upgrade() -> None:
    """Take the column out of the view, then out of the table."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    _make_view("decision.reports")
    op.execute("ALTER TABLE agent.decisions DROP COLUMN IF EXISTS note_for_next_run")


def downgrade() -> None:
    """Put the column back, empty, and show it again."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE agent.decisions ADD COLUMN IF NOT EXISTS note_for_next_run TEXT")
    _make_view("decision.reports,\n       decision.note_for_next_run")
