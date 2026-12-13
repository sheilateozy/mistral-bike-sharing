"""add the agent and llm group roles and their grants

Two roles that cannot log in themselves and only hold privileges. A login gets
its rights by being a member of one:

- `agent_rw`, for the agent's own code: reads every table and view of the default
  schema, and reads and writes rows in schema `agent`. It can change no collected
  table and create nothing.
- `llm_ro`, for SQL an LLM writes: reads the tables and views named in
  `LLM_READS` (the ones `velib/table_map.md` tells the LLM about) and the tables
  of schema `agent`. Nothing else, and no write of any kind.

The logins themselves are made outside this file (Terraform, `infra/logins.tf`),
each as a member of one of these roles and of nothing else.

What guards the data is the missing privileges. Two more doors are closed for
every login that does not own the database: temporary tables (PostgreSQL lets
everyone make them by default) and running functions that are created later.
The login that runs the migrations owns the tables and the database, so it
keeps all its rights.

Every statement can run again over itself, so this revision is safe to re-apply.
The privileges for tables "created later" cover tables made by the login that
runs this revision, which is the one that runs every migration.

Sources (read 13 Dec 2026): PostgreSQL 17 "Privileges", "ALTER DEFAULT
PRIVILEGES", "DROP OWNED" and "Schemas" (since version 15 nobody but the owner
may create objects in schema public).

Revision ID: 5d48d6a6f74e
Revises: 3ef84ff0b581
Create Date: 2026-12-14 01:06:33.575975
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "5d48d6a6f74e"
down_revision: str | Sequence[str] | None = "3ef84ff0b581"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Written out here, not read from the table map, so this file keeps meaning the
# same thing when the map changes. A table added to the map needs a new revision.
LLM_READS = (
    "station_hourly",
    "station_hourly_model",
    "network_hourly",
    "station_neighbours_hourly",
    "calendar_hourly",
    "weather_actuals_hourly",
    "weather_forecasts_hourly",
    "station_weather_point",
    "stations",
    "flows_15min",
    "station_status_15min",
)
GROUP_ROLES = ("agent_rw", "llm_ro")
# `GRANT ... ON DATABASE` needs the database's name, which differs between live and tests.
_ON_THIS_DATABASE = """
DO $$ BEGIN
  EXECUTE format('{verb} TEMPORARY ON DATABASE %I {whom} PUBLIC', current_database());
END $$
"""


def upgrade() -> None:
    """Create the two group roles and give each exactly its privileges."""
    # Grants take a short lock on each table they name. If a writer holds one, give up
    # after 5 seconds instead of queueing in front of the collector.
    op.execute("SET LOCAL lock_timeout = '5s'")
    for role in GROUP_ROLES:
        op.execute(
            f"""
            DO $$ BEGIN
              IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN
                CREATE ROLE {role} NOLOGIN;
              END IF;
            END $$
            """
        )
    op.execute(_ON_THIS_DATABASE.format(verb="REVOKE", whom="FROM"))
    op.execute("ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA public, agent TO agent_rw, llm_ro")

    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent_rw")
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO agent_rw")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA agent TO agent_rw")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA agent TO agent_rw")
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agent"
        " GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO agent_rw"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agent GRANT USAGE, SELECT ON SEQUENCES TO agent_rw"
    )

    op.execute(f"GRANT SELECT ON {', '.join(LLM_READS)} TO llm_ro")
    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA agent TO llm_ro")
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA agent GRANT SELECT ON TABLES TO llm_ro")


def downgrade() -> None:
    """Take every privilege back, drop the two roles, and reopen the two default doors.

    A login that was a member stays, with no rights left beyond PostgreSQL's defaults.
    """
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Revokes everything granted to the roles here, default privileges included.
    op.execute("DROP OWNED BY agent_rw, llm_ro")
    op.execute("DROP ROLE agent_rw, llm_ro")
    op.execute("ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO PUBLIC")
    op.execute(_ON_THIS_DATABASE.format(verb="GRANT", whom="TO"))
