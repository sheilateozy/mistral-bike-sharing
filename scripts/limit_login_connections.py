"""Cap how many connections the agent, llm, llm_replay and llm_station logins may hold at once.

A runaway caller then cannot take every connection from the collector. Run it
as the collector's login, inside a collector pod, after Terraform has created
the four logins (safe to run again):

    kubectl -n velib exec -i POD -c collector -- python - < scripts/limit_login_connections.py

Cloud SQL may refuse: the logins are created by Google's API, and a login may
only alter roles it administers. On a refusal nothing is changed, and the cap
has to live in the code that uses the logins.
"""

import os
import sys

import sqlalchemy

# Small next to the database's limit, and enough for one agent process each.
LIMITS = {"agent": 10, "llm": 5, "llm_replay": 5, "llm_station": 5}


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
                " WHERE rolname IN ('agent', 'llm', 'llm_replay', 'llm_station')"
                " ORDER BY 1"
            )
        ).all()
    for login, limit in held:
        sys.stdout.write(f"{login}: at most {limit} connections\n")
    return 0 if {row[0]: row[1] for row in held} == LIMITS else 1


if __name__ == "__main__":
    sys.exit(main())
