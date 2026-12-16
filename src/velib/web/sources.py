"""The databases the page reads: one engine per source, and every session read-only.

Each connection starts with `default_transaction_read_only` on, so every
transaction on it is read-only and Postgres itself refuses a write. A statement that runs longer than `STATEMENT_TIMEOUT_MS`
is stopped by the server, so a slow query can never hold a database.

A copy of the page holds at most `MAX_CONNECTIONS` connections in all. Two sources
that read the same database share one engine, so in the cloud, where both weeks
read the live database, one pool holds them all.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from typing import Final

import psycopg
import pydantic
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio

from velib.agent.tables import SCHEMA, AgentHour
from velib.web.config import WebSettings
from velib.web.schemas import Source, SourceName, SourceState

logger = logging.getLogger(__name__)

STATEMENT_TIMEOUT_MS: Final = 10_000
# Connections one copy of the page may hold, across every source: with at most two
# copies, the page never holds more than 8 of the database's.
MAX_CONNECTIONS: Final = 4
CONNECT_TIMEOUT_SECONDS: Final = 5
# How long the page waits to learn whether a source can be read at all.
CHECK_SECONDS: Final = 8.0
TITLES: Final[dict[SourceName, str]] = {
    "development": "Development runs",
    "live": "Live runs",
}


class Sources:
    """The page's engines, one per source, made when first needed and closed at shutdown."""

    def __init__(self, settings: WebSettings) -> None:
        self._settings = settings
        # One engine per database, keyed by its URL.
        self._engines: dict[str, sqlalchemy.ext.asyncio.AsyncEngine] = {}

    @property
    def offered(self) -> list[SourceName]:
        """The sources this server offers, in the switch's order."""
        return list(self._settings.sources)

    def _url(self, name: SourceName) -> pydantic.SecretStr | None:
        """The database URL of source `name`, if this server has one."""
        return self._settings.url_of(name)

    def pool_limit(self) -> int:
        """The most connections one engine may hold: `MAX_CONNECTIONS` shared out
        between the distinct databases the offered sources read."""
        urls = {url.get_secret_value() for name in self.offered if (url := self._url(name))}
        return MAX_CONNECTIONS // max(1, len(urls))

    def _engine(self, name: SourceName) -> sqlalchemy.ext.asyncio.AsyncEngine:
        """The engine of source `name`'s database, which must have a URL (see `check`)."""
        url = self._url(name)
        if url is None:
            raise ValueError(f"source {name} has no database URL")
        key = url.get_secret_value()
        if key not in self._engines:
            limit = self.pool_limit()
            self._engines[key] = sqlalchemy.ext.asyncio.create_async_engine(
                key,
                # Half kept open, the rest opened when busy and closed after.
                pool_size=max(1, limit // 2),
                max_overflow=limit - max(1, limit // 2),
                pool_pre_ping=True,
                pool_recycle=1800,
                connect_args={
                    "connect_timeout": CONNECT_TIMEOUT_SECONDS,
                    "options": (
                        "-c default_transaction_read_only=on"
                        f" -c statement_timeout={STATEMENT_TIMEOUT_MS}"
                    ),
                },
            )
        return self._engines[key]

    @contextlib.asynccontextmanager
    async def session(
        self, name: SourceName
    ) -> AsyncGenerator[sqlalchemy.ext.asyncio.AsyncSession]:
        """A read-only session on source `name`, closed at the end of the block."""
        async with sqlalchemy.ext.asyncio.AsyncSession(self._engine(name)) as session:
            yield session

    async def check(self, name: SourceName) -> Source:
        """Whether source `name` answers now and has the agent tables, said in a plain sentence."""
        title = TITLES[name]
        if self._url(name) is None:
            return _source(
                name, SourceState.NOT_CONFIGURED, f"The {title.lower()} aren't set up here."
            )
        try:
            async with asyncio.timeout(CHECK_SECONDS), self.session(name) as session:
                connection = await session.connection()
                has_tables = await connection.run_sync(
                    lambda sync: sqlalchemy.inspect(sync).has_table(
                        AgentHour.__tablename__, schema=SCHEMA
                    )
                )
        except (
            sqlalchemy.exc.OperationalError,
            psycopg.OperationalError,
            OSError,
            TimeoutError,
        ) as failure:
            # Only the kind of failure is logged: its text can hold a host name or a login.
            logger.warning("source %s unreachable: %s", name, type(failure).__name__)
            return _source(
                name, SourceState.UNREACHABLE, f"Can't reach the {title.lower()} right now."
            )
        if not has_tables:
            return _source(
                name, SourceState.NO_AGENT_TABLES, f"The {title.lower()} have no agent tables yet."
            )
        return _source(name, SourceState.READY, None)

    async def close(self) -> None:
        """Close every engine the page made."""
        for engine in self._engines.values():
            await engine.dispose()
        self._engines.clear()


def _source(name: SourceName, state: SourceState, message: str | None) -> Source:
    """Source `name` in `state`, with the sentence the reader sees."""
    return Source(name=name, title=TITLES[name], state=state, message=message)
