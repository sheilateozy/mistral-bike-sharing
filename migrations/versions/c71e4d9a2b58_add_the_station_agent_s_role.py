"""add the station agent's role: exactly the asof views its table maps describe

The hourly job's agent must never be able to tell a live run from a replay
(revision e5a1d8c3f702 explains why). Schema `asof` also serves nightly replays,
and `asof.plans` shows `run_kind`, `label`, `agent_run_id` and `published_at`,
which a nightly replay's own map example needs. So the station agent reads
through a role of its own, `llm_asof_station_ro`, instead of `llm_asof_ro`.

It is an allow-list. It gets USAGE on schema `asof` and SELECT on the 18 views
the station agent's two table maps describe, and nothing else: not `plans`,
`plan_curves` or `plan_scores`, and no default privilege, so a view added to
`asof` later is readable only once a revision grants it on purpose. A revision
that makes one of these views again (DROP and CREATE) must grant it again; a
test checks the role reads exactly the views the maps describe.

`llm_asof_ro` is unchanged and keeps the whole schema for nightly replays.

Every statement can run again over itself. Going back drops the role; a member
login stays, with no rights left.

Revision ID: c71e4d9a2b58
Revises: f3c9a2b7d104
Create Date: 2026-12-15 20:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "c71e4d9a2b58"
down_revision: str | Sequence[str] | None = "f3c9a2b7d104"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "asof"
ROLE = "llm_asof_station_ro"
# The views the hourly map (table_map.md) and the station map (table_map_station.md) describe.
VIEWS = (
    "station_hourly",
    "station_hourly_model",
    "network_hourly",
    "station_neighbours_hourly",
    "station_neighbours",
    "calendar_hourly",
    "weather_actuals_hourly",
    "weather_forecasts_hourly",
    "station_weather_point",
    "stations",
    "flows_15min",
    "station_status_15min",
    "forecast_runs",
    "forecasts",
    "forecast_scores",
    "needs",
    "anomalies",
    "decisions",
)


def upgrade() -> None:
    """Create the role and grant it each view by name."""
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
    op.execute(f"GRANT SELECT ON {', '.join(f'{SCHEMA}.{name}' for name in VIEWS)} TO {ROLE}")


def downgrade() -> None:
    """Take every right back and drop the role."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM {ROLE}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM {ROLE}")
    op.execute(f"DROP ROLE IF EXISTS {ROLE}")
