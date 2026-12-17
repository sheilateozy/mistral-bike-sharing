"""Set the llm_station login's defaults and check what the agent and llm_station logins can do.

Run by scripts/logins/check_logins.sh, which opens the tunnel to the database and pipes
in the two passwords, one per line: the agent's, then the llm_station's.
Prints one line per check and exits 0 only if every check came out as expected.
The only row it writes is deleted again in the same transaction.

It also checks, as the agent login and from the catalog alone, that the two
retired logins `llm` and `llm_replay` hold no role and no privilege on any
table or view in schemas agent, asof and public. Revision 4e7b65011bee dropped
their roles, but the logins can still connect until they are deleted from the
instance; once deleted, they pass as gone.
"""

import argparse
import asyncio
import datetime
import sys
from typing import LiteralString

import psycopg
import psycopg.errors
import psycopg.sql
import sqlalchemy

from velib.agent.job.setup import check_login as query_login
from velib.agent.station_agent.tools import run_sql

CONNECT_SECONDS = 15
# What the LLM's login gets as its own defaults (see the shell script for why).
LLM_DEFAULTS = {"default_transaction_read_only": "on", "statement_timeout": "30s"}
# The logins of the removed nightly design: left on the instance until deleted, with no rights.
RETIRED_LOGINS = ("llm", "llm_replay")
# A login's memberships, and what it holds any right on in schemas agent, asof and public:
# a table or view (any right of the whole relation, or any of the four a single column can
# carry), a sequence (reading or moving it), or the schema itself (CREATE). USAGE on a
# schema alone reads nothing, and every login has it on public, so it is left out.
# Functions are left out too: every role may run them, by PostgreSQL's default and
# revision 5d48d6a6f74e. Rights through PUBLIC or a member role count: the login has them.
RETIRED_LOGIN_FACTS = """
    SELECT (SELECT coalesce(string_agg(g.rolname, ',' ORDER BY g.rolname), '')
            FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
            WHERE m.member = r.oid),
           (SELECT coalesce(string_agg(what, ', ' ORDER BY what), '')
            FROM (SELECT n.nspname || '.' || c.relname AS what
                  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname IN ('agent', 'asof', 'public')
                    AND ((c.relkind IN ('r', 'v', 'm', 'p', 'f')
                          AND (has_table_privilege(r.oid, c.oid, 'SELECT, INSERT, UPDATE,
                                                   DELETE, TRUNCATE, REFERENCES, TRIGGER,
                                                   MAINTAIN')
                               OR has_any_column_privilege(r.oid, c.oid,
                                                           'SELECT, INSERT, UPDATE, REFERENCES')))
                         OR (c.relkind = 'S'
                             AND has_sequence_privilege(r.oid, c.oid, 'USAGE, SELECT, UPDATE')))
                  UNION ALL
                  SELECT 'schema ' || n.nspname FROM pg_namespace n
                  WHERE n.nspname IN ('agent', 'asof', 'public')
                    AND has_schema_privilege(r.oid, n.oid, 'CREATE')) AS held)
    FROM pg_roles r WHERE r.rolname = %s
"""
INSERT_A_RUN = """
    INSERT INTO agent.forecast_runs
      (forecast_run_id, source, model, settings, as_of, run_kind, started_at, status)
    VALUES (gen_random_uuid(), 'timestral', 'login check', '{}', now(), 'replay', now(), 'ok')
"""


def refused(connection: psycopg.Connection, statement: str) -> bool:
    """Whether the database refuses `statement` for lack of a privilege; nothing is kept."""
    try:
        connection.execute(statement)  # ty: ignore[no-matching-overload] # fixed text from this file
    except psycopg.errors.InsufficientPrivilege:
        return True
    finally:
        connection.rollback()
    return False


def role_facts(connection: psycopg.Connection) -> str:
    """The login's own role flags and the roles it is a member of, as one line."""
    row = connection.execute(
        """
        SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls,
               coalesce((SELECT string_agg(g.rolname, ',' ORDER BY g.rolname)
                         FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
                         WHERE m.member = r.oid), ''),
               coalesce(array_to_string(rolconfig, ', '), '')
        FROM pg_roles r WHERE rolname = current_user
        """
    ).fetchone()
    connection.rollback()
    if row is None:
        raise RuntimeError("the login has no row in pg_roles")
    return (
        f"superuser={row[0]} createrole={row[1]} createdb={row[2]} replication={row[3]}"
        f" bypassrls={row[4]} member_of=[{row[5]}] defaults=[{row[6]}]"
    )


def set_defaults(login: psycopg.Connection) -> None:
    """Give the login its own defaults: read-only transactions and a statement limit."""
    # On a second run the read-only default is already there and would refuse the change.
    login.execute("SET default_transaction_read_only = off")
    # The setting counts from the next transaction on.
    login.commit()
    for name, value in LLM_DEFAULTS.items():
        login.execute(
            psycopg.sql.SQL("ALTER ROLE CURRENT_USER SET {} = {}").format(
                psycopg.sql.Identifier(name), psycopg.sql.Literal(value)
            )
        )
    login.commit()


def fails_with(
    connection: psycopg.Connection, statement: LiteralString, errors: tuple[type[Exception], ...]
) -> bool:
    """Whether `statement` fails with one of `errors`; nothing is kept."""
    try:
        connection.execute(statement)
    except errors:
        return True
    except psycopg.Error:
        return False
    finally:
        connection.rollback()
    return False


def passes_the_start_up_check(url: sqlalchemy.URL) -> bool:
    """Whether the login at `url` passes the hourly job's own start-up check on its query login."""

    async def check() -> bool:
        engine = run_sql.make_query_engine(url.render_as_string(hide_password=False))
        try:
            await query_login.check_query_login(engine)
        except query_login.QueryLoginTooWide:
            return False
        finally:
            await engine.dispose()
        return True

    return asyncio.run(check())


def retired_login_checks(
    connection: psycopg.Connection, logins: tuple[str, ...] = RETIRED_LOGINS
) -> list[tuple[str, bool]]:
    """Whether each retired login is gone, or holds no role and no right on a table or view."""
    results: list[tuple[str, bool]] = []
    for login in logins:
        row = connection.execute(RETIRED_LOGIN_FACTS, (login,)).fetchone()
        connection.rollback()
        if row is None:
            results.append((f"{login} is gone from the database", True))
            continue
        member_of, rights_on = row
        sys.stdout.write(f"{login}: member_of=[{member_of}] rights_on=[{rights_on}]\n")
        results += [
            (f"{login} (retired) is a member of no role", member_of == ""),
            (
                f"{login} (retired) holds no right in schemas agent, asof or public",
                rights_on == "",
            ),
        ]
    return results


def asof_checks(login: psycopg.Connection, user: str, role: str) -> list[tuple[str, bool]]:
    """What the login of schema asof (llm_station) can and cannot do, one check per line."""
    facts = role_facts(login)
    sys.stdout.write(f"{user}: {facts}\n")
    # A clock a day back, so rows after it exist: the views must hide them.
    clock = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(days=1)
    login.execute("SELECT set_config('velib.as_of', %s, true)", (clock.isoformat(),))
    newest = login.execute(
        "SELECT max(ts) FROM asof.station_status_15min WHERE ts > %s",
        (clock - datetime.timedelta(hours=1),),
    ).fetchone()
    login.rollback()
    newest_ts = None if newest is None else newest[0]
    # The defaults are switched off first, so it is the privileges that refuse.
    login.execute("SET default_transaction_read_only = off")
    login.commit()
    return [
        (
            f"{user} is a member of {role} only, with no admin flag",
            f"member_of=[{role}]" in facts and "True" not in facts,
        ),
        (
            f"{user} has its two defaults",
            all(f"{k}={v}" in facts for k, v in LLM_DEFAULTS.items()),
        ),
        (
            f"{user} reads asof.station_status_15min up to the clock and not past it",
            newest_ts is not None and clock - datetime.timedelta(hours=1) < newest_ts <= clock,
        ),
        (
            f"{user} gets an error from a view when no clock is set",
            # Never set in this session, or set earlier and now '' (not a time).
            fails_with(
                login,
                "SELECT 1 FROM asof.station_hourly LIMIT 1",
                (psycopg.errors.UndefinedObject, psycopg.errors.InvalidDatetimeFormat),
            ),
        ),
        (
            f"{user} is refused the real table public.station_hourly",
            refused(login, "SELECT 1 FROM public.station_hourly LIMIT 1"),
        ),
        (
            f"{user} is refused schema agent",
            refused(login, "SELECT 1 FROM agent.decisions LIMIT 1"),
        ),
        (
            f"{user} is refused CREATE TEMP TABLE",
            refused(login, f"CREATE TEMP TABLE made_by_{user} (n int)"),
        ),
    ]


def main() -> int:
    """Run every check; return 0 if all came out as expected, else 1."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    agent_password, station_password = sys.stdin.read().split()
    results: list[tuple[str, bool]] = []

    def url(user: str, password: str) -> sqlalchemy.URL:
        return sqlalchemy.URL.create(
            "postgresql+psycopg",
            username=user,
            password=password,
            host="127.0.0.1",
            port=args.port,
            database=args.database,
            query={"connect_timeout": str(CONNECT_SECONDS)},
        )

    def connect(user: str, password: str) -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1",
            port=args.port,
            dbname=args.database,
            user=user,
            password=password,
            connect_timeout=CONNECT_SECONDS,
        )

    with connect("llm_station", station_password) as station:
        set_defaults(station)
    # A new session, so the defaults just set are the ones in force.
    with connect("llm_station", station_password) as station:
        results += asof_checks(station, "llm_station", "llm_asof_station_ro")
    start_up = (
        "llm_station passes the hourly job's start-up check: it reads exactly"
        f" the {len(query_login.ALLOWED)} allowed views and has no access to schema agent"
    )
    results.append((start_up, passes_the_start_up_check(url("llm_station", station_password))))

    with connect("agent", agent_password) as agent:
        results += retired_login_checks(agent)
        facts = role_facts(agent)
        sys.stdout.write(f"agent: {facts}\n")
        results += [
            (
                "agent is a member of agent_rw only, with no admin flag",
                "member_of=[agent_rw]" in facts and "True" not in facts,
            ),
            (
                "agent can SELECT from a collected table",
                agent.execute(
                    "SELECT count(*) FROM (SELECT 1 FROM stations LIMIT 1) one"
                ).fetchone()
                is not None,
            ),
        ]
        agent.rollback()
        results += [
            (
                "agent is refused an INSERT into a collected table",
                refused(agent, "INSERT INTO stations (station_id) VALUES (-1)"),
            ),
            (
                "agent is refused CREATE TABLE in schema agent",
                refused(agent, "CREATE TABLE agent.made_by_agent (n int)"),
            ),
        ]
        inserted = agent.execute(INSERT_A_RUN + " RETURNING forecast_run_id").fetchone()
        if inserted is None:
            raise RuntimeError("the INSERT returned no row")
        deleted = agent.execute(
            "DELETE FROM agent.forecast_runs WHERE forecast_run_id = %s", inserted
        ).rowcount
        agent.commit()
        results.append(
            ("agent inserted one row in schema agent and deleted it again", deleted == 1)
        )

    for name, ok in results:
        sys.stdout.write(f"{'ok    ' if ok else 'WRONG '} {name}\n")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
