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
import uuid

import psycopg.errors
import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.exc
import sqlalchemy.pool
import sqlalchemy.schema

from velib.agent import tables
from velib.agent.job.setup import check_login as query_login
from velib.agent.station_agent.tools import run_sql
from velib.shared import database_tables

CONNECT_SECONDS = 15
# What the LLM's login gets as its own defaults (see the shell script for why).
LLM_DEFAULTS = {"default_transaction_read_only": "on", "statement_timeout": "30s"}
# The logins of the removed nightly design: left on the instance until deleted, with no rights.
RETIRED_LOGINS = ("llm", "llm_replay")
# What a login may hold a right on, in these schemas: a table or view (any right of the whole
# relation, or any of the four a single column can carry), a sequence (reading or moving
# it), or the schema itself (CREATE). USAGE on a schema alone reads nothing, and every
# login has it on public, so it is left out. Functions are left out too: every role may run
# them, by PostgreSQL's default and revision 5d48d6a6f74e. Rights through PUBLIC or a member
# role count: the login has them.
CHECKED_SCHEMAS = ("agent", "asof", "public")
COLUMN_RIGHTS = ("SELECT", "INSERT", "UPDATE", "REFERENCES")
TABLE_RIGHTS = (*COLUMN_RIGHTS, "DELETE", "TRUNCATE", "TRIGGER", "MAINTAIN")
SEQUENCE_RIGHTS = ("USAGE", "SELECT", "UPDATE")
# Tables, views, materialised views, partitioned and foreign tables.
TABLE_KINDS = ("r", "v", "m", "p", "f")
SEQUENCE_KIND = "S"

OID = sqlalchemy.dialects.postgresql.OID
PG_ROLES = sqlalchemy.table(
    "pg_roles",
    sqlalchemy.column("oid", OID),
    sqlalchemy.column("rolname", sqlalchemy.String),
    sqlalchemy.column("rolsuper"),
    sqlalchemy.column("rolcreaterole"),
    sqlalchemy.column("rolcreatedb"),
    sqlalchemy.column("rolreplication"),
    sqlalchemy.column("rolbypassrls"),
    sqlalchemy.column("rolconfig"),
    schema="pg_catalog",
)
PG_AUTH_MEMBERS = sqlalchemy.table(
    "pg_auth_members",
    sqlalchemy.column("roleid", OID),
    sqlalchemy.column("member", OID),
    schema="pg_catalog",
)
ASOF_READINGS = sqlalchemy.table(
    "station_status_15min",
    sqlalchemy.column("ts", sqlalchemy.DateTime(timezone=True)),
    schema="asof",
)
ASOF_HOURS = sqlalchemy.table("station_hourly", schema="asof")
REAL_HOURS = sqlalchemy.table("station_hourly", schema="public")
DECISIONS = sqlalchemy.table("decisions", schema="agent")


def login_engine(url: sqlalchemy.URL) -> sqlalchemy.Engine:
    """An engine whose every connection is a new session, so a login's new defaults count."""
    return sqlalchemy.create_engine(
        url,
        poolclass=sqlalchemy.pool.NullPool,
        connect_args={"connect_timeout": CONNECT_SECONDS},
    )


def one_row_of(table: sqlalchemy.TableClause) -> sqlalchemy.Executable:
    """A read of one row of `table` that names no column."""
    return sqlalchemy.select(sqlalchemy.literal(1)).select_from(table).limit(1)


def new_table(name: str, schema: str | None = None, *, temporary: bool) -> sqlalchemy.Executable:
    """The CREATE TABLE of a table with one column."""
    return sqlalchemy.schema.CreateTable(
        sqlalchemy.Table(
            name,
            sqlalchemy.MetaData(),
            sqlalchemy.Column("n", sqlalchemy.Integer),
            schema=schema,
            prefixes=["TEMPORARY"] if temporary else [],
        )
    )


def refused(connection: sqlalchemy.Connection, statement: sqlalchemy.Executable) -> bool:
    """Whether the database refuses `statement` for lack of a privilege; nothing is kept."""
    try:
        connection.execute(statement)
    except sqlalchemy.exc.DBAPIError as error:
        if isinstance(error.orig, psycopg.errors.InsufficientPrivilege):
            return True
        raise
    finally:
        connection.rollback()
    return False


def roles_of(connection: sqlalchemy.Connection, login_oid: int) -> str:
    """The roles a login is a member of, by name, with commas between them."""
    names = connection.scalars(
        sqlalchemy.select(PG_ROLES.c.rolname)
        .join(PG_AUTH_MEMBERS, PG_AUTH_MEMBERS.c.roleid == PG_ROLES.c.oid)
        .where(PG_AUTH_MEMBERS.c.member == login_oid)
    )
    return ",".join(sorted(names))


def role_facts(connection: sqlalchemy.Connection) -> str:
    """The login's own role flags and the roles it is a member of, as one line."""
    row = connection.execute(
        sqlalchemy.select(PG_ROLES).where(PG_ROLES.c.rolname == sqlalchemy.func.current_user())
    ).one()
    member_of = roles_of(connection, row.oid)
    connection.rollback()
    return (
        f"superuser={row.rolsuper} createrole={row.rolcreaterole} createdb={row.rolcreatedb}"
        f" replication={row.rolreplication} bypassrls={row.rolbypassrls}"
        f" member_of=[{member_of}] defaults=[{', '.join(row.rolconfig or ())}]"
    )


def allow_writes(login: sqlalchemy.Connection) -> None:
    """Switch off the session's read-only default, from its next transaction on."""
    login.execute(
        sqlalchemy.select(sqlalchemy.func.set_config("default_transaction_read_only", "off", False))
    )
    login.commit()


def set_defaults(login: sqlalchemy.Connection) -> None:
    """Give the login its own defaults: read-only transactions and a statement limit."""
    # On a second run the read-only default is already there and would refuse the change.
    allow_writes(login)
    for name, value in LLM_DEFAULTS.items():
        login.execute(
            sqlalchemy.text(f"ALTER ROLE CURRENT_USER SET {name} = '{value}'")  # noqa: SQL001 - SQLAlchemy has no ALTER ROLE, and it takes no bound values; both come from LLM_DEFAULTS
        )
    login.commit()


def fails_with(
    connection: sqlalchemy.Connection,
    statement: sqlalchemy.Executable,
    errors: tuple[type[Exception], ...],
) -> bool:
    """Whether `statement` fails with one of `errors`; nothing is kept."""
    try:
        connection.execute(statement)
    except sqlalchemy.exc.DBAPIError as error:
        return isinstance(error.orig, errors)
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


def rights_of(connection: sqlalchemy.Connection, login_oid: int) -> list[str]:
    """Everything in CHECKED_SCHEMAS that a login holds a right on, by name."""
    login = sqlalchemy.literal(login_oid, OID)
    schemas, relations = run_sql.CATALOG_NAMESPACES, run_sql.CATALOG_RELATIONS
    has = sqlalchemy.func
    in_schemas = (
        sqlalchemy.select(schemas.c.nspname, relations.c.relname)
        .join_from(relations, schemas, schemas.c.oid == relations.c.relnamespace)
        .where(schemas.c.nspname.in_(CHECKED_SCHEMAS))
    )
    # The answer is a column, not a filter: the database may try filters in any order, and
    # has_sequence_privilege fails on a table.
    on_tables = in_schemas.add_columns(
        has.has_table_privilege(login, relations.c.oid, ", ".join(TABLE_RIGHTS))
        | has.has_any_column_privilege(login, relations.c.oid, ", ".join(COLUMN_RIGHTS))
    ).where(relations.c.relkind.in_(TABLE_KINDS))
    on_sequences = in_schemas.add_columns(
        has.has_sequence_privilege(login, relations.c.oid, ", ".join(SEQUENCE_RIGHTS))
    ).where(relations.c.relkind == SEQUENCE_KIND)
    on_schemas = sqlalchemy.select(
        schemas.c.nspname, has.has_schema_privilege(login, schemas.c.oid, "CREATE")
    ).where(schemas.c.nspname.in_(CHECKED_SCHEMAS))
    held = [
        f"{schema}.{name}"
        for statement in (on_tables, on_sequences)
        for schema, name, has_right in connection.execute(statement)
        if has_right
    ]
    held += [
        f"schema {schema}" for schema, has_right in connection.execute(on_schemas) if has_right
    ]
    return sorted(held)


def retired_login_checks(
    connection: sqlalchemy.Connection, logins: tuple[str, ...] = RETIRED_LOGINS
) -> list[tuple[str, bool]]:
    """Whether each retired login is gone, or holds no role and no right on a table or view."""
    results: list[tuple[str, bool]] = []
    for login in logins:
        oid = connection.scalar(
            sqlalchemy.select(PG_ROLES.c.oid).where(PG_ROLES.c.rolname == login)
        )
        if oid is None:
            results.append((f"{login} is gone from the database", True))
            continue
        member_of, rights_on = roles_of(connection, oid), rights_of(connection, oid)
        sys.stdout.write(f"{login}: member_of=[{member_of}] rights_on=[{', '.join(rights_on)}]\n")
        results += [
            (f"{login} (retired) is a member of no role", not member_of),
            (f"{login} (retired) holds no right in schemas agent, asof or public", not rights_on),
        ]
    connection.rollback()
    return results


def asof_checks(login: sqlalchemy.Connection, user: str, role: str) -> list[tuple[str, bool]]:
    """What the login of schema asof (llm_station) can and cannot do, one check per line."""
    facts = role_facts(login)
    sys.stdout.write(f"{user}: {facts}\n")
    # A clock a day back, so rows after it exist: the views must hide them.
    clock = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(days=1)
    login.execute(
        sqlalchemy.select(
            sqlalchemy.func.set_config(run_sql.CLOCK_SETTING, clock.isoformat(), True)
        )
    )
    newest_ts = login.scalar(
        sqlalchemy.select(sqlalchemy.func.max(ASOF_READINGS.c.ts)).where(
            ASOF_READINGS.c.ts > clock - datetime.timedelta(hours=1)
        )
    )
    login.rollback()
    # The defaults are switched off first, so it is the privileges that refuse.
    allow_writes(login)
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
                one_row_of(ASOF_HOURS),
                (psycopg.errors.UndefinedObject, psycopg.errors.InvalidDatetimeFormat),
            ),
        ),
        (
            f"{user} is refused the real table public.station_hourly",
            refused(login, one_row_of(REAL_HOURS)),
        ),
        (
            f"{user} is refused schema agent",
            refused(login, one_row_of(DECISIONS)),
        ),
        (
            f"{user} is refused CREATE TEMP TABLE",
            refused(login, new_table(f"made_by_{user}", temporary=True)),
        ),
    ]


def agent_checks(agent: sqlalchemy.Connection) -> list[tuple[str, bool]]:
    """What the agent login can and cannot do; the one row it writes is deleted again."""
    facts = role_facts(agent)
    sys.stdout.write(f"agent: {facts}\n")
    # No error is the proof: an empty table still counts as readable.
    agent.execute(one_row_of(sqlalchemy.table("stations", schema="public")))
    agent.rollback()
    results = [
        (
            "agent is a member of agent_rw only, with no admin flag",
            "member_of=[agent_rw]" in facts and "True" not in facts,
        ),
        ("agent can SELECT from a collected table", True),
        (
            "agent is refused an INSERT into a collected table",
            refused(agent, sqlalchemy.insert(database_tables.Station).values(station_id=-1)),
        ),
        (
            "agent is refused CREATE TABLE in schema agent",
            refused(agent, new_table("made_by_agent", tables.SCHEMA, temporary=False)),
        ),
    ]
    run_id = uuid.uuid4()
    agent.execute(
        sqlalchemy.insert(tables.ForecastRun).values(
            forecast_run_id=run_id,
            source="timestral",
            model="login check",
            settings={},
            as_of=sqlalchemy.func.now(),
            run_kind="replay",
            started_at=sqlalchemy.func.now(),
            status="ok",
        )
    )
    deleted = agent.execute(
        sqlalchemy.delete(tables.ForecastRun).where(tables.ForecastRun.forecast_run_id == run_id)
    ).rowcount
    agent.commit()
    return [
        *results,
        ("agent inserted one row in schema agent and deleted it again", deleted == 1),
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
        )

    station_engine = login_engine(url("llm_station", station_password))
    with station_engine.connect() as station:
        set_defaults(station)
    # A new session, so the defaults just set are the ones in force.
    with station_engine.connect() as station:
        results += asof_checks(station, "llm_station", "llm_asof_station_ro")
    start_up = (
        "llm_station passes the hourly job's start-up check: it reads exactly"
        f" the {len(query_login.ALLOWED)} allowed views and has no access to schema agent"
    )
    results.append((start_up, passes_the_start_up_check(url("llm_station", station_password))))

    with login_engine(url("agent", agent_password)).connect() as agent:
        results += retired_login_checks(agent)
        results += agent_checks(agent)

    for name, ok in results:
        sys.stdout.write(f"{'ok    ' if ok else 'WRONG '} {name}\n")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
