"""Cap how many connections the agent, llm, llm_replay, llm_station and web logins may hold.

A runaway caller then cannot take every connection from the collector. The
`llm` and `llm_replay` logins hold no role since revision 4e7b65011bee, so they
can read nothing; their caps stay until Terraform removes the two logins. Run it
as the collector's login, from your own machine and never inside a pod, after
Terraform has created the logins (safe to run again). Open a tunnel to
the database proxy in a collector pod, which logs the collector in without a
password:

    kubectl -n velib port-forward pod/POD 15432:5432

Then, in another terminal, with USER being the output of
`terraform -chdir=infra output -raw collector_database_user` with its `@`
written as `%40`:

    DATABASE_URL=postgresql+psycopg://USER@127.0.0.1:15432/velib \
      uv run python scripts/limit_login_connections.py

Cloud SQL may refuse: the logins are created by Google's API, and a login may
only alter roles it administers. On a refusal nothing is changed, and the cap
has to live in the code that uses the logins.
"""

import os
import sys

import sqlalchemy

# Small next to the database's limit, and enough for one agent process each. The
# activity page (web) runs at most 2 copies of 4 connections each (src/velib/web/sources.py).
LIMITS = {"agent": 10, "llm": 5, "llm_replay": 5, "llm_station": 5, "web": 8}


def main() -> int:
    """Set every limit in one transaction and print what the database now holds."""
    engine = sqlalchemy.create_engine(os.environ["DATABASE_URL"])
    with engine.begin() as connection:
        connection.execute(sqlalchemy.text("SET LOCAL lock_timeout = '5s'"))
        for login, limit in LIMITS.items():
            # Role names cannot be bound as parameters; both come from LIMITS above.
            connection.execute(sqlalchemy.text(f'ALTER ROLE "{login}" CONNECTION LIMIT {limit:d}'))
        held = connection.execute(
            sqlalchemy.text(
                "SELECT rolname, rolconnlimit FROM pg_roles"
                " WHERE rolname IN ('agent', 'llm', 'llm_replay', 'llm_station', 'web')"
                " ORDER BY 1"
            )
        ).all()
    for login, limit in held:
        sys.stdout.write(f"{login}: at most {limit} connections\n")
    return 0 if {row[0]: row[1] for row in held} == LIMITS else 1


if __name__ == "__main__":
    sys.exit(main())
