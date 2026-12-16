"""The databases the page reads: one engine per source, and every session read-only.

Each connection starts with `default_transaction_read_only` on, so every
transaction on it is read-only and Postgres itself refuses a write. A statement that runs longer than `STATEMENT_TIMEOUT_MS`
is stopped by the server, so a slow query can never hold a database.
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
CONNECT_TIMEOUT_SECONDS: Final = 5
# How long the page waits to learn whether a source can be read at all.
CHECK_SECONDS: Final = 8.0
TITLES: Final[dict[SourceName, str]] = {
    "development": "Development week",
    "live": "Live week",
}


class Sources:
    """The page's engines, one per source, made when first needed and closed at shutdown."""

    def __init__(self, settings: WebSettings) -> None:
        self._settings = settings
        self._engines: dict[SourceName, sqlalchemy.ext.asyncio.AsyncEngine] = {}

    @property
    def offered(self) -> list[SourceName]:
        """The sources this server offers, in the switch's order."""
        return list(self._settings.sources)

    def _url(self, name: SourceName) -> pydantic.SecretStr | None:
        """The database URL of source `name`, if this server has one."""
        if name == "development":
            return self._settings.development_database_url
        return self._settings.live_database_url

    def _engine(self, name: SourceName) -> sqlalchemy.ext.asyncio.AsyncEngine:
        """The engine of source `name`, which must have a URL (see `check`)."""
        if name not in self._engines:
            url = self._url(name)
            if url is None:
                raise ValueError(f"source {name} has no database URL")
            self._engines[name] = sqlalchemy.ext.asyncio.create_async_engine(
                url.get_secret_value(),
                pool_size=2,
                max_overflow=2,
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
        return self._engines[name]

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
                name, SourceState.NOT_CONFIGURED, f"The {title.lower()} isn't set up here."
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
                name, SourceState.NO_AGENT_TABLES, f"The {title.lower()} has no agent tables yet."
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
