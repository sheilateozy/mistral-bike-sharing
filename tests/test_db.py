"""Upsert: rows are inserted, then overwritten in place when their primary key comes again."""

import datetime
import zoneinfo

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib import db
from velib.models import StationStatus

PARIS = zoneinfo.ZoneInfo("Europe/Paris")
MARK = datetime.datetime(2026, 12, 12, 15, 0, tzinfo=PARIS)  # 14:00 UTC


def status_rows(count: int, bikes: int) -> list[dict[str, object]]:
    """`count` station rows at the same 15-minute mark, all holding `bikes` bikes."""
    return [
        {
            "station_id": station_id,
            "ts": MARK,
            "reading_at": MARK - datetime.timedelta(minutes=1),
            "bikes": bikes,
            "docks": 20 - bikes,
            "mechanical": bikes,
            "ebikes": 0,
            "is_installed": True,
            "is_renting": True,
            "is_returning": True,
            "last_reported": None,
            "is_dead": False,
            "readings_got": 15,
            "readings_empty": 0,
            "readings_full": 0,
        }
        for station_id in range(count)
    ]


async def test_upsert_inserts_then_overwrites_more_than_one_batch(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    async with session_factory.begin() as session:
        await db.upsert(session, StationStatus, status_rows(1500, bikes=3))
    async with session_factory.begin() as session:
        await db.upsert(session, StationStatus, status_rows(1500, bikes=7))

    async with session_factory() as session:
        count, low, high = (
            await session.execute(
                sqlalchemy.select(
                    sqlalchemy.func.count(),
                    sqlalchemy.func.min(StationStatus.bikes),
                    sqlalchemy.func.max(StationStatus.docks),
                )
            )
        ).one()
        first = await session.get(StationStatus, (0, MARK))

    assert (count, low, high) == (1500, 7, 13)
    assert first is not None
    assert first.ts == datetime.datetime(2026, 12, 12, 14, 0, tzinfo=datetime.UTC)
    assert first.ts.tzinfo is not None


async def test_upsert_with_no_rows_does_nothing(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    async with session_factory.begin() as session:
        await db.upsert(session, StationStatus, [])
        count = await session.scalar(sqlalchemy.select(sqlalchemy.func.count(StationStatus.ts)))

    assert count == 0


async def test_upsert_leaves_the_commit_to_the_caller(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    async with session_factory() as session:
        await db.upsert(session, StationStatus, status_rows(2, bikes=1))
        await session.rollback()

    async with session_factory() as session:
        count = await session.scalar(sqlalchemy.select(sqlalchemy.func.count(StationStatus.ts)))

    assert count == 0
