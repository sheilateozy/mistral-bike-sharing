"""Upsert: rows are inserted, then overwritten in place when their primary key comes again."""

import datetime
import zoneinfo

import pytest
import sqlalchemy
import sqlalchemy.event
import sqlalchemy.ext.asyncio

from velib.shared import database
from velib.shared.database_tables import StationStatus

PARIS = zoneinfo.ZoneInfo("Europe/Paris")
MARK = datetime.datetime(2026, 12, 12, 15, 0, tzinfo=PARIS)  # 14:00 UTC


def status_rows(count: int, *, later: bool = False) -> list[dict[str, object]]:
    """`count` station rows at the same 15-minute mark.

    The `later` version differs from the first in every non-key column, so a test
    can tell which version each column holds.
    """
    return [
        {
            "station_id": station_id,
            "ts": MARK,
            "reading_at": MARK - datetime.timedelta(minutes=1 if later else 9),
            "bikes": 7 if later else 3,
            "docks": 13 if later else 17,
            "mechanical": 5 if later else 3,
            "ebikes": 2 if later else 0,
            "is_installed": not later,
            "is_renting": not later,
            "is_returning": not later,
            "last_reported": MARK - datetime.timedelta(minutes=2) if later else None,
            "is_dead": later,
            "readings_got": 15 if later else 14,
            "readings_empty": 4 if later else 0,
            "readings_full": 1 if later else 0,
        }
        for station_id in range(count)
    ]


async def read_all_statuses(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> list[dict[str, object]]:
    """Every station_status_15min row as a plain dict, in station order."""
    async with session_factory() as session:
        result = await session.execute(
            sqlalchemy.select(StationStatus.__table__).order_by(StationStatus.station_id)
        )
        return [dict(row) for row in result.mappings()]


async def test_upsert_inserts_then_overwrites_every_column(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    async with session_factory.begin() as session:
        await database.upsert(session, StationStatus, status_rows(1500))
    assert await read_all_statuses(session_factory) == status_rows(1500)

    async with session_factory.begin() as session:
        await database.upsert(session, StationStatus, status_rows(1500, later=True))
    rows = await read_all_statuses(session_factory)

    assert rows == status_rows(1500, later=True)
    first_ts = rows[0]["ts"]
    assert isinstance(first_ts, datetime.datetime)
    assert first_ts.tzinfo is not None
    assert first_ts == datetime.datetime(2026, 12, 12, 14, 0, tzinfo=datetime.UTC)


async def test_upsert_sends_at_most_1000_rows_per_statement(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    inserts: list[str] = []

    def record(*args: object) -> None:
        """Keep each INSERT statement the engine sends (args[2] is the SQL text)."""
        statement = str(args[2])
        if statement.startswith("INSERT"):
            inserts.append(statement)

    sqlalchemy.event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        async with session_factory.begin() as session:
            await database.upsert(session, StationStatus, status_rows(2500))
    finally:
        sqlalchemy.event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert len(inserts) == 3
    assert len(await read_all_statuses(session_factory)) == 2500


async def test_upsert_with_no_rows_does_nothing(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    async with session_factory.begin() as session:
        await database.upsert(session, StationStatus, [])
        count = await session.scalar(sqlalchemy.select(sqlalchemy.func.count(StationStatus.ts)))

    assert count == 0


async def test_upsert_leaves_the_commit_to_the_caller(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    async with session_factory() as session:
        await database.upsert(session, StationStatus, status_rows(2))
        await session.rollback()

    async with session_factory() as session:
        count = await session.scalar(sqlalchemy.select(sqlalchemy.func.count(StationStatus.ts)))

    assert count == 0


@pytest.mark.parametrize(
    ("columns", "expected"),
    [
        # Our widest table has under 20 columns: the usual 1,000 rows fit easily.
        (13, 1000),
        # A much wider table gets fewer rows, so one statement stays under the parameter limit.
        (100, 327),
        # Postgres allows at most 1,600 columns in a table.
        (1600, 20),
    ],
)
def test_rows_per_statement_never_passes_the_parameter_limit(columns: int, expected: int) -> None:
    assert database.rows_per_statement(columns) == expected
    assert expected * columns <= database.MAX_STATEMENT_PARAMETERS
