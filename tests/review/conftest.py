"""Fixtures for the review's tests: a scratch schema to query, and an engine for the LLM."""

from collections.abc import AsyncIterator, Iterator

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent.review import sql

# Two schemas hold a table of the same name with different rows, like the live
# tables and one replay's views of them.
SCRATCH = "review_scratch"
REPLAY = "review_replay"


@pytest.fixture(scope="module")
def scratch_tables(database_url: str) -> Iterator[None]:
    """A small `rides` table in each of the two scratch schemas.

    Removed when the test file is done: the migration tests share this database
    and compare every schema in it with the models.
    """
    engine = sqlalchemy.create_engine(database_url)
    with engine.begin() as connection:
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
    yield
    with engine.begin() as connection:
        for schema in (SCRATCH, REPLAY):
            connection.execute(sqlalchemy.text(f"DROP SCHEMA {schema} CASCADE"))
    engine.dispose()


@pytest.fixture
async def query_engine(
    database_url: str,
    scratch_tables: None,  # noqa: ARG001 - asked for so the scratch tables exist
) -> AsyncIterator[sqlalchemy.ext.asyncio.AsyncEngine]:
    """The engine `query_data` uses, on the test database."""
    engine = sql.make_query_engine(database_url)
    yield engine
    await engine.dispose()


@pytest.fixture
def runner(query_engine: sqlalchemy.ext.asyncio.AsyncEngine) -> sql.QueryRunner:
    """A runner that reads the scratch schema, with the real 30-second limit."""
    return sql.QueryRunner(query_engine, schemas=(SCRATCH,))
