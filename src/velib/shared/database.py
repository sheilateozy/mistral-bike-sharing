"""Database access: the async engine, sessions, and the upsert every job writes with."""

from collections.abc import Mapping, Sequence
from typing import Any, Final, cast

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib.shared.database_tables import Base

# Rows per INSERT statement. Big enough that 1,500 stations go out in two
# statements; small enough that one statement stays a modest size. It is a fixed
# fact of this code, the same on a laptop and in the cluster, so it lives here
# and not in the settings.
UPSERT_BATCH_ROWS: Final = 1000
# One statement can't carry unlimited values: Postgres counts them in 16 bits.
# 32,700 is the ceiling SQLAlchemy's own bulk insert uses, safe on every driver.
MAX_STATEMENT_PARAMETERS: Final = 32_700


def rows_per_statement(column_count: int) -> int:
    """How many rows one INSERT may carry for a table with `column_count` columns.

    Each row uses one parameter per column. The usual batch is `UPSERT_BATCH_ROWS`;
    a very wide table gets fewer rows, so the statement never passes
    `MAX_STATEMENT_PARAMETERS`.
    """
    return min(UPSERT_BATCH_ROWS, MAX_STATEMENT_PARAMETERS // column_count)


def make_engine(
    database_url: str, *, wait_seconds: float = 30
) -> sqlalchemy.ext.asyncio.AsyncEngine:
    """An async engine for a `postgresql+psycopg://` URL, with a small pool.

    Two connections plus two spare is plenty for one collector copy, and keeps both
    copies well under the database's connection limit. Connections are checked
    before use and replaced every 30 minutes, so a dropped proxy connection heals.
    Work that finds all four busy waits up to `wait_seconds` for one, then fails.
    """
    return sqlalchemy.ext.asyncio.create_async_engine(
        database_url,
        pool_size=2,
        max_overflow=2,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=wait_seconds,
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
    updates the same row twice. Sends the rows in batches of `rows_per_statement`.
    Does not commit: the caller owns the transaction.
    """
    # Declarative models always map a Table; the base class only promises a FromClause.
    table = cast(sqlalchemy.Table, model.__table__)
    batch = rows_per_statement(len(table.columns))
    for start in range(0, len(rows), batch):
        insert = sqlalchemy.dialects.postgresql.insert(table).values(
            list(rows[start : start + batch])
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
