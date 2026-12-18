"""add the agent and llm group roles and their grants

Two roles that cannot log in themselves and only hold privileges. A login gets
its rights by being a member of one:

- `agent_rw`, for the agent's own code: reads every table and view of the default
  schema, and reads and writes rows in schema `agent`. It can change no collected
  table and create nothing.
- `llm_ro`, for SQL the agent writes: reads the tables and views named in
  `LLM_READS` (the ones `velib/table_map.md` tells the agent about) and the tables
  of schema `agent`. Nothing else, and no write of any kind.

The logins themselves are made outside this file (Terraform, `infra/logins.tf`),
each as a member of one of these roles and of nothing else.

What guards the tables is the missing privileges. Two more doors are closed for
every login outside the role that owns the database: temporary tables
(PostgreSQL lets everyone make them by default) and running functions that are
created later. The login that runs the migrations owns the tables and is a
member of the role that owns the database, so it keeps all its rights.

What privileges cannot stop, for any login: creating "large objects"
(`lo_create`, `lo_from_bytea`), which need no privilege and stay in the
database, changing its own settings with `ALTER ROLE`, and taking advisory
locks. PostgreSQL refuses the first two inside a read-only transaction. So
the code that runs the agent's SQL as the `llm` login must run each statement on
its own inside `BEGIN READ ONLY`, on a connection it then closes. The
read-only default on the login is a convenience, not the guard: a session can
switch it off.

Rule for later revisions: no view in schema `agent` without a new grants
revision. The grants on that schema cover views too, so a plain view there over
a table of the default schema would let the `agent` login write that collected
table through the view, and let the `llm` login read a table that is not on its
list. Create such a view `WITH (security_invoker = true)`, or grant on it by
name in its own revision.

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
    "station_neighbours",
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
    # A grant changes only the catalog row of each table it names and does not wait for
    # the collector's writes. The limit is for whatever else might hold one of those rows.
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
    Every privilege is revoked by name: `DROP OWNED BY` would be shorter, but a login
    that is not a superuser may not run it on roles it created (PostgreSQL 16 and later).
    """
    op.execute("SET LOCAL lock_timeout = '5s'")
    roles = ", ".join(GROUP_ROLES)
    for schema in ("public", "agent"):
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} REVOKE ALL ON TABLES FROM {roles}")
        op.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} REVOKE ALL ON SEQUENCES FROM {roles}"
        )
        op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {roles}")
        op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM {roles}")
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM {roles}")
    op.execute(f"DROP ROLE {roles}")
    op.execute("ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO PUBLIC")
    op.execute(_ON_THIS_DATABASE.format(verb="GRANT", whom="TO"))
