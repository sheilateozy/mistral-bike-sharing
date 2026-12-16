"""add the answer-key judge's role: the station data behind the agent's views, nothing else

The answer-key judge works out each station-day's real problems after the day, from
the whole day and what came after it. So it reads the station data in schema public
with no clock cut, not the `asof` views. It must never see what the agent decided,
ran or found, nor the evals: seeing an answer first pulls a judge towards it. So it
reads through a role of its own, `answer_key_ro`.

It is an allow-list. It gets SELECT on the 12 station-data relations the agent's
`asof` views of the hourly data are built on, and nothing in schema agent or asof:
no forecasts, no need list, no anomalies, decisions, runs, tool calls or evals. No
default privilege, so a relation added later is readable only once a revision
grants it on purpose. A test checks the role reads exactly these.

Every statement can run again over itself. Going back drops the role; a member
login stays, with no rights left.

Revision ID: 48c0a44d920c
Revises: 3da93b6ccdc7
Create Date: 2026-12-16 22:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "48c0a44d920c"
down_revision: str | Sequence[str] | None = "3da93b6ccdc7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "public"
ROLE = "answer_key_ro"
RELATIONS = (
    "calendar_hourly",
    "flows_15min",
    "network_hourly",
    "station_hourly",
    "station_hourly_model",
    "station_neighbours",
    "station_neighbours_hourly",
    "station_status_15min",
    "station_weather_point",
    "stations",
    "weather_actuals_hourly",
    "weather_forecasts_hourly",
)


def upgrade() -> None:
    """Create the role and grant it each relation by name."""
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
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {ROLE}")
    op.execute(f"GRANT SELECT ON {', '.join(f'{SCHEMA}.{name}' for name in RELATIONS)} TO {ROLE}")


def downgrade() -> None:
    """Take every right back and drop the role."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM {ROLE}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM {ROLE}")
    op.execute(f"DROP ROLE IF EXISTS {ROLE}")
