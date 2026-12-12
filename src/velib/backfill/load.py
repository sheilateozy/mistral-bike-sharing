"""Write backfilled rows: only rows that aren't there yet, and a log of every batch.

The collector writes with an upsert, which overwrites. The backfill must never
change a row the collector wrote, so it has its own write: the same batched
INSERT, but a row whose primary key is already in the table is skipped. Loading
the same batch twice therefore adds nothing the second time.
"""

import datetime
from collections.abc import Mapping, Sequence
from typing import Any, cast

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib import db
from velib.models import BackfillLog, Base

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


async def insert_new(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    model: type[Base],
    rows: Sequence[Mapping[str, Any]],
) -> int:
    """Insert the `rows` whose primary key isn't in `model`'s table yet; returns how many.

    A row whose key exists is skipped, never updated. Each row must give every
    column. Sends the rows in batches of `db.rows_per_statement`. Does not commit:
    the caller owns the transaction.
    """
    # Declarative models always map a Table; the base class only promises a FromClause.
    table = cast(sqlalchemy.Table, model.__table__)
    batch = db.rows_per_statement(len(table.columns))
    key = list(table.primary_key.columns)
    inserted = 0
    for start in range(0, len(rows), batch):
        result = await session.execute(
            sqlalchemy.dialects.postgresql.insert(table)
            .values(list(rows[start : start + batch]))
            .on_conflict_do_nothing(index_elements=key)
            # RETURNING gives back only the rows Postgres really added, so they can be counted.
            .returning(key[0])
        )
        inserted += len(result.all())
    return inserted


async def logged_batches(session_factory: SessionFactory, dataset: str) -> set[str]:
    """The names of the batches of `dataset` that some earlier run already loaded."""
    async with session_factory() as session:
        found = await session.scalars(
            sqlalchemy.select(BackfillLog.batch).where(BackfillLog.dataset == dataset).distinct()
        )
        return set(found.all())


def log_entry(
    *,
    dataset: str,
    source: str,
    batch: str,
    times: Sequence[datetime.datetime],
    rows_inserted: int,
) -> BackfillLog:
    """The `backfill_log` row for one loaded batch; `times` are its rows' times, one per row."""
    return BackfillLog(
        dataset=dataset,
        source=source,
        batch=batch,
        first_time=min(times),
        last_time=max(times),
        rows_built=len(times),
        rows_inserted=rows_inserted,
        loaded_at=datetime.datetime.now(datetime.UTC),
    )
