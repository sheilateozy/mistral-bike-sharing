"""Fixtures for the review's tests: a scratch schema to query, and an engine for the agent."""

import secrets
from collections.abc import AsyncIterator, Iterator

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent.station_agent.tools import run_sql

# Two schemas hold a table of the same name with different rows, like the live
# tables and one replay's views of them.
SCRATCH = "review_scratch"
REPLAY = "review_replay"
# A login like the agent's: not a superuser, and it may only read the scratch tables.
READER = "review_reader"


def _drop_reader(connection: sqlalchemy.Connection) -> None:
    """Remove the reader login and everything granted to it, if it exists."""
    exists = connection.scalar(
        sqlalchemy.text("SELECT count(*) FROM pg_roles WHERE rolname = :name"), {"name": READER}
    )
    if exists:
        connection.execute(sqlalchemy.text(f"DROP OWNED BY {READER}"))
        connection.execute(sqlalchemy.text(f"DROP ROLE {READER}"))


@pytest.fixture(scope="module")
def scratch_tables(database_url: str) -> Iterator[str]:
    """A small `rides` table in each of the two scratch schemas, and a login that can only read them.

    Gives the reader login's database URL. Everything is removed when the test
    file is done: the migration tests share this database and compare every
    schema in it with the models.
    """
    engine = sqlalchemy.create_engine(database_url)
    password = secrets.token_hex(16)
    with engine.begin() as connection:
        _drop_reader(connection)
        connection.execute(
            sqlalchemy.text(f"CREATE ROLE {READER} LOGIN NOSUPERUSER PASSWORD '{password}'")
        )
        for schema, days in ((SCRATCH, 3), (REPLAY, 2)):
            connection.execute(sqlalchemy.text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.execute(sqlalchemy.text(f"CREATE SCHEMA {schema}"))
            connection.execute(
                sqlalchemy.text(
                    f"CREATE TABLE {schema}.rides (station_id bigint, day date, pickups integer,"
                    " note text)"
                )
            )
            connection.execute(
                sqlalchemy.text(
                    f"INSERT INTO {schema}.rides "  # noqa: S608 - the schema is one of the two constants above
                    "SELECT 7, date '2026-11-25' + n, 10 * (n + 1), '50% full' "
                    "FROM generate_series(0, :last) AS n"
                ),
                {"last": days - 1},
            )
            connection.execute(sqlalchemy.text(f"GRANT USAGE ON SCHEMA {schema} TO {READER}"))
            connection.execute(
                sqlalchemy.text(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {READER}")
            )
        # The project's own tables too, as the agent's real login will have: read only.
        for schema in ("public", "agent"):
            connection.execute(sqlalchemy.text(f"GRANT USAGE ON SCHEMA {schema} TO {READER}"))
            connection.execute(
                sqlalchemy.text(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {READER}")
            )
    reader = sqlalchemy.make_url(database_url).set(username=READER, password=password)
    yield reader.render_as_string(hide_password=False)
    with engine.begin() as connection:
        for schema in (SCRATCH, REPLAY):
            connection.execute(sqlalchemy.text(f"DROP SCHEMA {schema} CASCADE"))
        _drop_reader(connection)
    engine.dispose()


@pytest.fixture
async def query_engine(scratch_tables: str) -> AsyncIterator[sqlalchemy.ext.asyncio.AsyncEngine]:
    """The engine `query_data` uses, logged in as the reader: no superuser, no write privilege."""
    engine = run_sql.make_query_engine(scratch_tables)
    yield engine
    await engine.dispose()


@pytest.fixture
def runner(query_engine: sqlalchemy.ext.asyncio.AsyncEngine) -> run_sql.QueryRunner:
    """A runner that reads the scratch schema, with the real 30-second limit."""
    return run_sql.QueryRunner(query_engine, schemas=(SCRATCH,))
