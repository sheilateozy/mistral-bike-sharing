"""`query_data`, the database side: runs one SQL statement read-only, with a time limit.

This runner is the guard, not the login. A session logged in as the LLM's login
can switch off that login's own read-only default, so nothing here relies on it.
Each query gets a fresh connection that is closed afterwards, and runs in a
transaction that code makes read-only before the query is sent. Inside it the
database refuses a write, a large object, ALTER ROLE and a switch back to
read-write, and it refuses two statements sent as one. Whatever a statement may
still set or lock is gone with its connection.

The LLM's text never comes here directly: `queries.ClockedQueries` first lets
only one SELECT through and fixes its clock (see `statement`). The tests try
every way out on this layer alone, as a login that is no superuser.

What only the login's own rights decide: which tables can be read at all. The
schemas a runner is given only say where a bare table name is looked up.
"""

import asyncio
import datetime
import decimal
import math
from collections.abc import Sequence
from typing import Any, Final

import pydantic
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio
import sqlalchemy.pool
import structlog

logger = structlog.get_logger()

# How long one query may run before the database stops it.
QUERY_TIMEOUT: Final = datetime.timedelta(seconds=30)
# How long to wait for the database to accept a connection.
CONNECT_SECONDS: Final = 10
# The database enforces the time limit. If the database itself goes silent, the
# runner gives up this long after the connect wait and the time limit have passed.
GRACE_SECONDS: Final = 5.0
# Postgres's code for "query cancelled", which is what its time limit raises
# (https://www.postgresql.org/docs/17/errcodes-appendix.html).
QUERY_CANCELLED: Final = "57014"


# The setting the views of schema `asof` read the run's clock from.
CLOCK_SETTING: Final = "velib.as_of"


# How many of the LLM's queries one process runs at the same time. The database
# has one CPU, and the collector that shares it must never be starved.
QUERIES_AT_ONCE: Final = 4


class QueryFailed(Exception):
    """A query that gave no rows; `str()` is the text to show the LLM, safe to log."""


class QueryResult(pydantic.BaseModel):
    """The rows of one query, with every value turned into something JSON can hold."""

    model_config = pydantic.ConfigDict(frozen=True)

    columns: list[str]
    rows: list[list[Any]]


def make_query_engine(database_url: str) -> sqlalchemy.ext.asyncio.AsyncEngine:
    """An engine for the LLM's queries on `database_url`, a `postgresql+psycopg://` URL.

    In production the URL is a login that can only read. Each query gets its own
    connection, so nothing one query sets can reach the next.
    """
    return sqlalchemy.ext.asyncio.create_async_engine(
        database_url,
        poolclass=sqlalchemy.pool.NullPool,
        # 0 makes the driver prepare every statement, and the database refuses to
        # prepare two statements sent as one: "commit; delete ..." can't get through.
        connect_args={"prepare_threshold": 0, "connect_timeout": CONNECT_SECONDS},
    )


class QueryRunner:
    """Runs the LLM's queries against the schemas one run may read."""

    def __init__(
        self,
        engine: sqlalchemy.ext.asyncio.AsyncEngine,
        schemas: Sequence[str],
        timeout: datetime.timedelta = QUERY_TIMEOUT,
        at_once: int = QUERIES_AT_ONCE,
    ) -> None:
        """`schemas` is where a table name with no schema is looked up, first match wins.

        At most `at_once` queries of this runner hold a connection at the same
        time; the others wait their turn. A process makes one runner and shares it.
        """
        self._engine = engine
        self._schemas = tuple(schemas)
        self._timeout = timeout
        self._turns = asyncio.Semaphore(at_once)

    async def run(self, query: str, *, as_of: datetime.datetime) -> QueryResult:
        """The rows `query` returns, all of them, with the run's clock set to `as_of`.

        `as_of` goes into the setting `velib.as_of`, which the views of schema
        `asof` cut their rows at. A login that reads other schemas ignores it.

        Raises `QueryFailed` with a text for the LLM if the database refuses the
        query, stops it at the time limit, can't be reached, or goes silent.
        """
        give_up_after = CONNECT_SECONDS + self._timeout.total_seconds() + GRACE_SECONDS
        try:
            # The wait for a turn is not counted: each query ahead is itself bounded.
            async with self._turns, asyncio.timeout(give_up_after):
                return await self._run(query, _clock_text(as_of))
        except TimeoutError as error:
            logger.warning("review_query_database_silent", seconds=give_up_after)
            raise QueryFailed(
                "The database did not answer in time. Try the query again."
            ) from error
        except sqlalchemy.exc.DBAPIError as error:
            # The connection itself failed. The driver's text can hold the address, so
            # only the kind of error is logged and the LLM gets a plain sentence.
            logger.warning("review_query_database_unreachable", error=type(error.orig).__name__)
            raise QueryFailed("The database could not be reached. Try the query again.") from error

    async def _run(self, query: str, clock: str) -> QueryResult:
        """Run `query` on a fresh connection, inside the limits and at the clock `clock`."""
        async with self._engine.connect() as connection:
            await connection.execute(self._limits(clock))
            try:
                result = await connection.exec_driver_sql(  # noqa: SQL001 - the LLM wrote this query; the limits above and the read-only login bound it
                    query,
                    # Without this the driver reads a % in the query as a placeholder.
                    execution_options={"no_parameters": True},
                )
            except sqlalchemy.exc.DBAPIError as error:
                raise QueryFailed(self._refusal(error)) from error
            answer = (
                QueryResult(
                    columns=list(result.keys()),
                    rows=[[_plain(value) for value in row] for row in result],
                )
                if result.returns_rows
                else QueryResult(columns=[], rows=[])
            )
            # The gate refuses every way to change a setting, and is the guard. This check
            # only catches a query that leaves the clock moved: one that moves it and sets
            # it back, or fails with row values in its error, is not caught here.
            after = await connection.scalar(
                sqlalchemy.select(sqlalchemy.func.current_setting(CLOCK_SETTING))
            )
            if after != clock:
                logger.warning("review_query_moved_the_clock")
                raise QueryFailed(
                    "The query changed a database setting, so its rows are not shown. "
                    "query_data can't change a setting."
                )
            return answer

    def _limits(self, clock: str) -> sqlalchemy.Executable:
        """The statement that bounds the transaction the LLM's query runs in.

        Read-only, the time limit, UTC, the schemas to read, and the run's clock.
        All five last until the transaction ends, and it is always rolled back.
        """
        quote = self._engine.dialect.identifier_preparer.quote_identifier
        milliseconds = round(self._timeout.total_seconds() * 1000)
        return sqlalchemy.select(
            sqlalchemy.func.set_config("transaction_read_only", "on", True),
            sqlalchemy.func.set_config("statement_timeout", str(milliseconds), True),
            sqlalchemy.func.set_config("TimeZone", "UTC", True),
            sqlalchemy.func.set_config(
                "search_path", ", ".join(quote(schema) for schema in self._schemas), True
            ),
            sqlalchemy.func.set_config(CLOCK_SETTING, clock, True),
        )

    def _refusal(self, error: sqlalchemy.exc.DBAPIError) -> str:
        """What to tell the LLM about a query the database refused or stopped."""
        if getattr(error.orig, "sqlstate", None) == QUERY_CANCELLED:
            return (
                f"The database stopped this query after {self._timeout.total_seconds():g} "
                "seconds. Ask a narrower question: one station, fewer days, sums and counts."
            )
        return str(error.orig).strip()


def _clock_text(as_of: datetime.datetime) -> str:
    """`as_of` as the text the setting holds: ISO 8601 in UTC, with its offset."""
    if as_of.tzinfo is None:
        raise ValueError("the clock needs a time zone, or the views' cut could move")
    return as_of.astimezone(datetime.UTC).isoformat()


def _plain(value: Any) -> Any:
    """`value` as something JSON can hold: numbers stay numbers, the rest becomes text.

    A whole `numeric` becomes an int and any other a float. NaN and infinity become
    text, because JSON has no way to write them.
    """
    match value:
        case None | bool() | int() | str():
            return value
        case float():
            return value if math.isfinite(value) else str(decimal.Decimal(value))
        case decimal.Decimal():
            if not value.is_finite():
                return str(value)
            return int(value) if value == value.to_integral_value() else float(value)
        case datetime.datetime() | datetime.date() | datetime.time():
            return value.isoformat()
        case bytes() | memoryview():
            return bytes(value).hex()
        case list() | tuple():
            return [_plain(item) for item in value]
        case dict():
            return {str(key): _plain(item) for key, item in value.items()}
        case _:
            return str(value)
