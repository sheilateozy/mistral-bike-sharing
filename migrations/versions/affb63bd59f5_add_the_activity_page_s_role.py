"""add the activity page's role: read exactly the tables the page shows

The activity page (src/velib/web) logs in as `web`, a member of the role `web_ro`.
It is an allow-list. The role gets USAGE on schemas `agent` and `public` and SELECT
on the eight tables the page reads, by name, and nothing else: no write, no other
table, no view, no sequence, and no default privilege, so a table added later is
readable only once a revision grants it on purpose. A revision that makes one of
these tables again (DROP and CREATE) must grant it again; a test checks the role
reads exactly these tables and that the page works with no more.

`agent.evals` is here on purpose: the page shows the day's total from it. No role for
the agent's SQL may read it (revision 3da93b6ccdc7), and the page is not the agent.

Every statement can run again over itself. Going back drops the role; a member
login stays, with no rights left.

Revision ID: affb63bd59f5
Revises: 3da93b6ccdc7
Create Date: 2026-12-16 18:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "affb63bd59f5"
down_revision: str | Sequence[str] | None = "3da93b6ccdc7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "web_ro"
# Schema => the tables the page reads there (src/velib/web/hour_view/read_hour.py and day_total.py).
TABLES = {
    "agent": (
        "agent_runs",
        "tool_calls",
        "agent_hours",
        "needs",
        "anomalies",
        "decisions",
        "evals",
    ),
    "public": ("stations",),
}


def upgrade() -> None:
    """Create the role and grant it each table by name."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        f"""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}') THEN
            CREATE ROLE {ROLE} NOLOGIN;
          END IF;
        END $$
        """
    )
    for schema, tables in TABLES.items():
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO {ROLE}")
        op.execute(f"GRANT SELECT ON {', '.join(f'{schema}.{name}' for name in tables)} TO {ROLE}")


def downgrade() -> None:
    """Take every right back and drop the role."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for schema in TABLES:
        op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {ROLE}")
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM {ROLE}")
    op.execute(f"DROP ROLE IF EXISTS {ROLE}")
