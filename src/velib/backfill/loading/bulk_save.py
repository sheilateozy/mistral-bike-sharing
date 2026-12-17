"""Write backfilled rows: only rows that aren't there yet, and a log of every batch.

The collector writes with an upsert, which overwrites. The backfill must never
change a row the collector wrote, so it has its own write: an INSERT that skips
a row whose primary key is already in the table. Loading the same batch twice
therefore adds nothing the second time.

Rows reach the database in one of two ways:

- small batches go in the INSERT itself (`insert_new`);
- big ones go the bulk way (`stage`, then `merge_staged`): the rows are written
  to a gzipped CSV file, the database imports that file itself into a staging
  table, and one INSERT ... SELECT moves the new rows to the real table. This is
  the usual "bulk copy into staging, then merge" pattern: the import can't skip
  rows that exist, and the merge can.

A staging table has the real table's columns and no keys, is UNLOGGED (it holds
nothing that isn't also in the file), and is dropped when the run ends well. After
a failure it is kept, rows and all, for a look; the next try empties it first.

Each table has one staging table, so two loads of the same table must never run
at once: the second would empty the stage under the first. `only_run` holds a
database lock for the length of a run and refuses a second one.
"""

import asyncio
import collections
import contextlib
import csv
import dataclasses
import datetime
import gzip
import pathlib
import zlib
from collections.abc import AsyncGenerator, Hashable, Iterable, Mapping, Sequence
from typing import Any, Protocol, cast

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.exc
import sqlalchemy.ext.asyncio
import structlog

from velib.shared import database
from velib.shared.database_tables import BackfillLog, Base

log = structlog.get_logger()

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


STAGE_PREFIX = "backfill_stage_"


class StagedRowsError(Exception):
    """The staging table doesn't hold exactly the rows that were sent."""


class AlreadyRunningError(Exception):
    """Another bulk load of the same table is running."""


class Importer(Protocol):
    """Something that can make the database import a CSV file into one of its tables."""

    async def import_csv(self, file: pathlib.Path, table: str, columns: Sequence[str]) -> None:
        """Append the rows of the gzipped CSV `file` to `table`, fields going to `columns`."""
        ...


@dataclasses.dataclass(frozen=True)
class Bulk:
    """The bulk path: who imports the files, where they are written, and the database."""

    importer: Importer
    folder: pathlib.Path
    session_factory: SessionFactory


def _table(model: type[Base]) -> sqlalchemy.Table:
    """The model's table. Declarative models always map a Table; the base only promises less."""
    return cast(sqlalchemy.Table, model.__table__)


def stage_table(model: type[Base]) -> sqlalchemy.Table:
    """The staging table for `model`: the same columns, no keys, not written to the WAL."""
    table = _table(model)
    return sqlalchemy.Table(
        STAGE_PREFIX + table.name,
        sqlalchemy.MetaData(),
        *(sqlalchemy.Column(column.name, column.type) for column in table.columns),
        prefixes=["UNLOGGED"],
    )


@contextlib.asynccontextmanager
async def only_run(session_factory: SessionFactory, model: type[Base]) -> AsyncGenerator[None]:
    """Hold the right to bulk-load `model`'s table until the block ends.

    Raises AlreadyRunningError, at once, if another run holds it. It is a
    Postgres advisory lock on a connection of its own, so it is also let go if
    this process dies.
    """
    key = zlib.crc32(stage_table(model).name.encode())
    engine = cast(sqlalchemy.ext.asyncio.AsyncEngine, session_factory.kw["bind"])
    # Autocommit: the lock must outlive every transaction, and an open one would sit idle.
    async with engine.connect() as held:
        connection = await held.execution_options(isolation_level="AUTOCOMMIT")
        if not await connection.scalar(
            sqlalchemy.select(sqlalchemy.func.pg_try_advisory_lock(key))
        ):
            raise AlreadyRunningError(f"another load of {_table(model).name} is running")
        try:
            yield
        finally:
            try:
                await connection.execute(sqlalchemy.select(sqlalchemy.func.pg_advisory_unlock(key)))
            except sqlalchemy.exc.DBAPIError:
                # The connection died during the run, and the lock died with it: nothing
                # to let go. Say so, because a second run could have started meanwhile.
                log.warning("load_lock_was_lost", table=_table(model).name)


def _field(value: object) -> object:
    """A value as Postgres reads it from CSV. None stays None: the writer leaves it unquoted."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    return value


def write_csv(
    file: pathlib.Path, columns: Sequence[str], rows: Iterable[Mapping[str, Any]]
) -> None:
    """Write `rows` as a gzipped CSV that Postgres's COPY reads back without loss.

    No header. Every value is quoted except NULL, which is an empty unquoted
    field: that is how COPY's CSV format tells NULL from an empty text.
    """
    with gzip.open(file, "wt", newline="", encoding="utf-8", compresslevel=6) as out:
        writer = csv.writer(out, quoting=csv.QUOTE_NOTNULL, lineterminator="\n")
        writer.writerows([_field(row[name]) for name in columns] for row in rows)


async def stage(bulk: Bulk, model: type[Base], rows: Sequence[Mapping[str, Any]]) -> None:
    """Put `rows` in `model`'s staging table, replacing whatever an earlier try left there."""
    table = stage_table(model)
    columns = [column.name for column in table.columns]
    async with bulk.session_factory() as session, session.begin():
        connection = await session.connection()
        await connection.run_sync(table.create, checkfirst=True)
        await session.execute(sqlalchemy.delete(table))
    bulk.folder.mkdir(parents=True, exist_ok=True)
    file = bulk.folder / f"{table.name}.csv.gz"
    try:
        await asyncio.to_thread(write_csv, file, columns, rows)
        await bulk.importer.import_csv(file, table.name, columns)
    finally:
        file.unlink(missing_ok=True)


async def merge_staged(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    model: type[Base],
    *,
    expected: int,
    count_by: str,
) -> collections.Counter[Hashable]:
    """Move the staged rows whose primary key isn't in `model`'s table yet, and empty the stage.

    Returns how many rows were added for each value of the column `count_by`. A
    row whose key exists is skipped, never updated. Raises StagedRowsError,
    before moving anything, unless the stage holds exactly `expected` rows. Does
    not commit: the caller owns the transaction.
    """
    table = _table(model)
    staged = stage_table(model)
    found = await session.scalar(sqlalchemy.select(sqlalchemy.func.count()).select_from(staged))
    if found != expected:
        raise StagedRowsError(f"{staged.name} holds {found} rows, {expected} were sent")
    names = [column.name for column in table.columns]
    result = await session.execute(
        sqlalchemy.dialects.postgresql.insert(table)
        .from_select(names, sqlalchemy.select(*(staged.columns[name] for name in names)))
        .on_conflict_do_nothing(index_elements=list(table.primary_key.columns))
        # RETURNING gives back only the rows Postgres really added, so they can be counted.
        .returning(table.columns[count_by])
    )
    added = collections.Counter(result.scalars().all())
    await session.execute(sqlalchemy.delete(staged))
    return added


async def drop_stages(session_factory: SessionFactory, models: Iterable[type[Base]]) -> None:
    """Drop the staging tables of `models`, if they exist."""
    async with session_factory() as session, session.begin():
        connection = await session.connection()
        for model in models:
            await connection.run_sync(stage_table(model).drop, checkfirst=True)


async def insert_new(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    model: type[Base],
    rows: Sequence[Mapping[str, Any]],
) -> int:
    """Insert the `rows` whose primary key isn't in `model`'s table yet; returns how many.

    A row whose key exists is skipped, never updated. Each row must give every
    column. Sends the rows in batches of `database.rows_per_statement`. Does not commit:
    the caller owns the transaction.
    """
    table = _table(model)
    batch = database.rows_per_statement(len(table.columns))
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
