"""Database access: the async engine, sessions, and the upsert every job writes with."""

from collections.abc import Mapping, Sequence
from typing import Any, cast

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib.models import Base

UPSERT_BATCH_ROWS = 1000


def make_engine(database_url: str) -> sqlalchemy.ext.asyncio.AsyncEngine:
    """An async engine for a `postgresql+psycopg://` URL, with a small pool.

    Two connections plus two spare is plenty for one collector copy, and keeps both
    copies well under the database's connection limit. Connections are checked
    before use and replaced every 30 minutes, so a dropped proxy connection heals.
    """
    return sqlalchemy.ext.asyncio.create_async_engine(
        database_url,
        pool_size=2,
        max_overflow=2,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=30,
    )


def make_session_factory(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]:
    """Sessions on `engine` whose objects stay readable after a commit."""
    return sqlalchemy.ext.asyncio.async_sessionmaker(engine, expire_on_commit=False)


async def upsert(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    model: type[Base],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    """Insert `rows` into `model`'s table, or overwrite the rows whose primary key exists.

    Every non-key column is set to the new value. Each row must give every column,
    and no two rows may share a primary key: Postgres refuses a statement that
    updates the same row twice. Sends at most 1,000 rows per statement (Postgres
    allows 65,535 parameters per statement). Does not commit: the caller owns the
    transaction.
    """
    # Declarative models always map a Table; the base class only promises a FromClause.
    table = cast(sqlalchemy.Table, model.__table__)
    for start in range(0, len(rows), UPSERT_BATCH_ROWS):
        insert = sqlalchemy.dialects.postgresql.insert(table).values(
            list(rows[start : start + UPSERT_BATCH_ROWS])
        )
        await session.execute(
            insert.on_conflict_do_update(
                index_elements=list(table.primary_key.columns),
                set_={
                    column.name: insert.excluded[column.name]
                    for column in table.columns
                    if not column.primary_key
                },
            )
        )
