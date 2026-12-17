"""Cap how many connections the agent, llm_station and web logins may hold at once.

A runaway caller then cannot take every connection from the collector. Run it
as the collector's login, from your own machine and never inside a pod, after
Terraform has created the logins (safe to run again). Open a tunnel to
the database proxy in a collector pod, which logs the collector in without a
password:

    kubectl -n velib port-forward pod/POD 15432:5432

Then, in another terminal, with USER being the output of
`terraform -chdir=infra output -raw collector_database_user` with its `@`
written as `%40`:

    DATABASE_URL=postgresql+psycopg://USER@127.0.0.1:15432/velib \
      uv run python scripts/logins/limit_login_connections.py

Cloud SQL may refuse: the logins are created by Google's API, and a login may
only alter roles it administers. On a refusal nothing is changed, and the cap
has to live in the code that uses the logins.
"""

import os
import sys
from collections.abc import Mapping

import sqlalchemy

# Small next to the database's limit, and enough for one agent process each. The
# activity page (web) runs at most 2 copies of 4 connections each (src/velib/web/databases.py).
LIMITS = {"agent": 10, "llm_station": 5, "web": 8}
PG_ROLES = sqlalchemy.table(
    "pg_roles",
    sqlalchemy.column("rolname", sqlalchemy.String),
    sqlalchemy.column("rolconnlimit", sqlalchemy.Integer),
    schema="pg_catalog",
)


def set_limits(connection: sqlalchemy.Connection, limits: Mapping[str, int]) -> dict[str, int]:
    """Set each login's limit; return the limits the database now holds for those logins."""
    connection.execute(
        sqlalchemy.select(
            sqlalchemy.func.set_config("lock_timeout", "5s", True)
        )  # this transaction only
    )
    quote = connection.dialect.identifier_preparer.quote
    for login, limit in limits.items():
        connection.execute(
            sqlalchemy.text(f"ALTER ROLE {quote(login)} CONNECTION LIMIT {limit:d}")  # noqa: SQL001 - SQLAlchemy has no ALTER ROLE, and it takes no bound values
        )
    held = connection.execute(
        sqlalchemy.select(PG_ROLES.c.rolname, PG_ROLES.c.rolconnlimit)
        .where(PG_ROLES.c.rolname.in_(limits))
        .order_by(PG_ROLES.c.rolname)
    )
    return {row.rolname: row.rolconnlimit for row in held}


def main() -> int:
    """Set every limit in one transaction and print what the database now holds."""
    engine = sqlalchemy.create_engine(os.environ["DATABASE_URL"])
    with engine.begin() as connection:
        held = set_limits(connection, LIMITS)
    for login, limit in held.items():
        sys.stdout.write(f"{login}: at most {limit} connections\n")
    return 0 if held == LIMITS else 1


if __name__ == "__main__":
    sys.exit(main())
