"""Shared test fixtures: a real Postgres 17 built by the real migrations, and fakes.

One Postgres container serves the whole test session. Its schema comes from
`alembic upgrade head`, so the tests also prove the migrations work. Each test
gets its own async engine (on its own event loop) and starts with empty tables.
"""

import logging
import pathlib
from collections.abc import AsyncIterator, Iterator

import alembic.command
import alembic.config
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import stamina
import structlog
import structlog.contextvars
import testcontainers.community.postgres
import testcontainers.core.config

from tests.support.fakes import MemoryObjectStore
from velib.shared import database
from velib.shared.config import Settings
from velib.shared.database_tables import Base

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def alembic_config(database_url: str) -> alembic.config.Config:
    """Alembic's config for this repo, pointed at `database_url` instead of DATABASE_URL."""
    config = alembic.config.Config(toml_file=REPO_ROOT / "pyproject.toml")
    config.attributes["database_url"] = database_url
    config.attributes["configure_logger"] = False
    return config


@pytest.fixture(autouse=True)
def reset_logging() -> Iterator[None]:
    """Put logging back after each test: one that runs a command switches it on for all."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """A fresh Postgres 17 in Docker, migrated to the newest revision, as a psycopg URL.

    Testcontainers' reaper container is off: it would need an image pull, and the
    commit gate blocks the internet. The `with` block still removes the container
    when the session ends.
    """
    testcontainers.core.config.testcontainers_config.ryuk_disabled = True
    with testcontainers.community.postgres.PostgresContainer(
        "postgres:17", driver="psycopg"
    ) as postgres:
        url = postgres.get_connection_url()
        alembic.command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[sqlalchemy.ext.asyncio.AsyncEngine]:
    """An async engine on the test database, with every table emptied first.

    "Every table" is what `Base.metadata` holds. The migrations ran in this
    process (see `database_url`), and `migrations/env.py` imports every module
    that defines tables, so the agent's tables are on the metadata by now.
    """
    test_engine = database.make_engine(database_url)
    tables = ", ".join(table.fullname for table in Base.metadata.sorted_tables)
    async with test_engine.begin() as connection:
        await connection.execute(sqlalchemy.text(f"TRUNCATE {tables}"))
    yield test_engine
    await test_engine.dispose()


@pytest.fixture
def session_factory(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]:
    """Sessions on the test database, made the same way the collector makes them."""
    return database.make_session_factory(engine)


@pytest.fixture
def store() -> MemoryObjectStore:
    """An empty in-memory object store standing in for the raw-file bucket."""
    return MemoryObjectStore()


@pytest.fixture
def settings(database_url: str, tmp_path: pathlib.Path) -> Settings:
    """Settings from explicit test values, never from the developer's environment or .env."""
    return Settings(
        _env_file=None,  # don't read a developer's .env
        database_url=database_url,
        raw_bucket="test-raw-bucket",
        heartbeat_file=tmp_path / "heartbeat",
        collector_name="test-collector",
        log_level="INFO",
    )


@pytest.fixture(autouse=True)
def no_retry_waits() -> Iterator[None]:
    """Retries don't pause between tries, so tests stay fast.

    `cap=True` keeps each function's own number of tries (the 100 is only an upper
    limit), so a test that counts tries proves the real setting.
    """
    with stamina.set_testing(True, attempts=100, cap=True):
        yield
