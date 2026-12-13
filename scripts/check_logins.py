"""Set the llm login's defaults and check what the agent and llm logins can do.

Run by scripts/check_logins.sh, which opens the tunnel to the database and pipes
in the two passwords (the agent's on the first line, the llm's on the second).
Prints one line per check and exits 0 only if every check came out as expected.
The only row it writes is deleted again in the same transaction.
"""

import argparse
import sys

import psycopg
import psycopg.errors
import psycopg.sql

CONNECT_SECONDS = 15
# What the llm login gets as its own defaults (see the shell script for why).
LLM_DEFAULTS = {"default_transaction_read_only": "on", "statement_timeout": "30s"}
INSERT_A_RUN = """
    INSERT INTO agent.forecast_runs
      (forecast_run_id, source, model, settings, as_of, run_kind, started_at, status)
    VALUES (gen_random_uuid(), 'baseline', 'login check', '{}', now(), 'replay', now(), 'ok')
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


def main() -> int:
    """Run every check; return 0 if all came out as expected, else 1."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    agent_password, llm_password = sys.stdin.read().split()
    results: list[tuple[str, bool]] = []

    def connect(user: str, password: str) -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1",
            port=args.port,
            dbname=args.database,
            user=user,
            password=password,
            connect_timeout=CONNECT_SECONDS,
        )

    with connect("llm", llm_password) as llm:
        # On a second run the read-only default is already there and would refuse the change.
        llm.execute("SET default_transaction_read_only = off")
        # The setting counts from the next transaction on.
        llm.commit()
        for name, value in LLM_DEFAULTS.items():
            llm.execute(
                psycopg.sql.SQL("ALTER ROLE CURRENT_USER SET {} = {}").format(
                    psycopg.sql.Identifier(name), psycopg.sql.Literal(value)
                )
            )
        llm.commit()
    # A new session, so the defaults just set are the ones in force.
    with connect("llm", llm_password) as llm:
        facts = role_facts(llm)
        sys.stdout.write(f"llm:   {facts}\n")
        results += [
            (
                "llm is a member of llm_ro only, with no admin flag",
                "member_of=[llm_ro]" in facts and "True" not in facts,
            ),
            ("llm has its two defaults", all(f"{k}={v}" in facts for k, v in LLM_DEFAULTS.items())),
            (
                "llm can SELECT from station_hourly_model",
                llm.execute(
                    "SELECT count(*) FROM (SELECT 1 FROM station_hourly_model LIMIT 1) one"
                ).fetchone()
                is not None,
            ),
        ]
        llm.rollback()
        # The defaults are switched off first, so it is the privileges that refuse.
        llm.execute("SET default_transaction_read_only = off")
        llm.commit()
        results += [
            (
                "llm is refused an INSERT",
                refused(llm, "INSERT INTO stations (station_id) VALUES (-1)"),
            ),
            ("llm is refused an INSERT in schema agent", refused(llm, INSERT_A_RUN)),
            ("llm is refused CREATE TABLE", refused(llm, "CREATE TABLE made_by_llm (n int)")),
            (
                "llm is refused CREATE TEMP TABLE",
                refused(llm, "CREATE TEMP TABLE made_by_llm (n int)"),
            ),
            (
                "llm is refused a collected table off its list",
                refused(llm, "SELECT 1 FROM fetch_log LIMIT 1"),
            ),
        ]

    with connect("agent", agent_password) as agent:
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
