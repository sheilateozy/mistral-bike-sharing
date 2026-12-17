"""Plant a frozen station: for some hours its count never moves and it has no trips.

Every table the agent can query shows the same fault. The network's totals keep the few
trips taken out here, and the forecast isn't made again.
"""

import datetime

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.models import Flow, StationHour, StationStatus

HOUR = datetime.timedelta(hours=1)


async def check_may_plant(session: sqlalchemy.ext.asyncio.AsyncSession) -> None:
    """Refuse a database whose name doesn't end in `_test`: the fault stays in it for good."""
    name = await session.scalar(sqlalchemy.select(sqlalchemy.func.current_database()))
    if not str(name).endswith("_test"):
        raise ValueError(f"{name}: plant a fault only in a copy whose name ends in _test")


async def freeze(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station_id: int,
    start: datetime.datetime,
    end: datetime.datetime,
) -> None:
    """Hold the station at the count it had at `start` until `end`, with no trips or vans.

    Raises:
        ValueError: The station has no count at `start`.
    """
    held = (
        await session.execute(
            sqlalchemy.select(
                StationStatus.bikes,
                StationStatus.docks,
                StationStatus.mechanical,
                StationStatus.ebikes,
            ).where(StationStatus.station_id == station_id, StationStatus.ts == start)
        )
    ).one_or_none()
    if held is None or not held.bikes or not held.docks:
        raise ValueError(f"station {station_id} needs some bikes and free docks to freeze at")
    no_trips = {"pickups": 0, "returns": 0, "truck_in": 0, "truck_out": 0}
    count = {**held._asdict(), "readings_empty": 0, "readings_full": 0}
    for table, values in (
        (StationStatus, count),
        (Flow, no_trips),
        (StationHour, count | no_trips),
    ):
        await session.execute(
            sqlalchemy.update(table)
            .where(table.station_id == station_id, table.ts > start, table.ts <= end)
            .values(values)
        )
