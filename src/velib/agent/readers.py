"""What the agent reads from the collector's tables, each read "as of" a time.

"As of" is the one rule here: a read takes only rows stamped at or before the
moment it is given, never the current time. So the same call gives the same
answer in a live run and in a replay of that night, as long as history has not
been corrected since.

The hourly views are not tables of the application, so they are described here
with the columns the agent reads.
"""

import dataclasses
import datetime
from collections.abc import Sequence

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent.plan import StationFacts
from velib.models import TIMESTAMPTZ, DayType, StationHour, StationStatus

HOUR = datetime.timedelta(hours=1)
QUARTER_MINUTES = 15
# An hour's flows are whole when all four of its quarter-hours were counted.
FLOW_MARKS_IN_AN_HOUR = 4
# A rate per minute served needs at least this many served minutes behind it.
MIN_SERVED_MINUTES = 120

MODEL_HOURS = sqlalchemy.table(
    "station_hourly_model",
    sqlalchemy.column("station_id", sqlalchemy.BigInteger),
    sqlalchemy.column("ts", TIMESTAMPTZ),
    sqlalchemy.column("pickups_model", sqlalchemy.Double),
    sqlalchemy.column("returns_model", sqlalchemy.Double),
    sqlalchemy.column("bikes", sqlalchemy.Integer),
    sqlalchemy.column("paris_hour", sqlalchemy.SmallInteger),
    sqlalchemy.column("day_type", sqlalchemy.String),
)
_CALENDAR_HOURS = sqlalchemy.table(
    "calendar_hourly",
    sqlalchemy.column("ts", TIMESTAMPTZ),
    sqlalchemy.column("paris_date", sqlalchemy.Date),
    sqlalchemy.column("paris_hour", sqlalchemy.SmallInteger),
    sqlalchemy.column("day_type", sqlalchemy.String),
)


@dataclasses.dataclass(frozen=True)
class UsualHour:
    """The usual riders of one station in one clock hour on one kind of day, per whole hour.

    A side is None when history has no hour in which it could be seen.
    """

    pickups: float | None
    returns: float | None


@dataclasses.dataclass(frozen=True)
class CalendarHour:
    """The Paris day and clock hour an hour STARTS in, and whether that day is a working day."""

    paris_date: datetime.date
    paris_hour: int
    working_day: bool


def last_hour_end(as_of: datetime.datetime) -> datetime.datetime:
    """The end of the last whole hour that had ended at `as_of`: `as_of` cut to the hour."""
    return as_of.astimezone(datetime.UTC).replace(minute=0, second=0, microsecond=0)


def last_quarter_mark(as_of: datetime.datetime) -> datetime.datetime:
    """The quarter-hour mark at or before `as_of`: the stamp of the newest 15-minute rows."""
    in_utc = as_of.astimezone(datetime.UTC)
    return in_utc.replace(
        minute=in_utc.minute - in_utc.minute % QUARTER_MINUTES, second=0, microsecond=0
    )


async def station_facts(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station_ids: Sequence[int],
    mark: datetime.datetime,
) -> dict[int, StationFacts]:
    """What each station reported at the quarter-hour `mark`, from `station_status_15min`.

    A station with no row stamped exactly `mark` is absent: an older row is not
    used in its place, because a station that skipped a mark has stopped reporting.
    """
    found = await session.scalars(
        sqlalchemy.select(StationStatus).where(
            StationStatus.station_id.in_(station_ids), StationStatus.ts == mark
        )
    )
    return {
        row.station_id: StationFacts(
            bikes=row.bikes,
            free_docks=row.docks,
            is_installed=row.is_installed,
            is_renting=row.is_renting,
            is_returning=row.is_returning,
            is_dead=row.is_dead,
        )
        for row in found
    }


async def usual_hours(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station_ids: Sequence[int],
    as_of: datetime.datetime,
) -> dict[tuple[int, int, bool], UsualHour]:
    """The usual riders per (station, Paris clock hour, is it a working day), as of `as_of`.

    The mean of the model-ready counts of `station_hourly_model` over every hour
    stamped at or before `as_of`. That view leaves hidden hours out (NULL), so an
    hour in which riders could not be served does not pull the mean down. A
    Saturday, a Sunday and a public holiday are one kind of day. A key with no
    row in history at all is absent.
    """
    hours = MODEL_HOURS.c
    working_day = hours.day_type == DayType.WORKING_DAY
    found = await session.execute(
        sqlalchemy.select(
            hours.station_id,
            hours.paris_hour,
            working_day,
            sqlalchemy.func.avg(hours.pickups_model),
            sqlalchemy.func.avg(hours.returns_model),
        )
        .where(hours.station_id.in_(station_ids), hours.ts <= as_of)
        .group_by(hours.station_id, hours.paris_hour, working_day)
    )
    return {
        (station_id, paris_hour, is_working_day): UsualHour(pickups=pickups, returns=returns)
        for station_id, paris_hour, is_working_day, pickups, returns in found
    }


async def served_rates(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station_ids: Sequence[int],
    as_of: datetime.datetime,
) -> dict[tuple[int, int, bool], UsualHour]:
    """The usual riders per (station, Paris clock hour, is it a working day), per minute served.

    The other way to say "usual", used to fill the hidden minutes of a real day.
    Pickups: all pickups, divided by all the minutes the station had a bike, times
    60. Returns: the same over the minutes it had a free dock. So an hour that was
    mostly empty still counts, for the minutes it was not. Only hours stamped at or
    before `as_of` with all four quarter-hours of flows and no out-of-service mark
    are used. A side with under `MIN_SERVED_MINUTES` served minutes is None.
    """
    hours = StationHour
    calendar = _CALENDAR_HOURS.c
    working_day = calendar.day_type == DayType.WORKING_DAY
    found = await session.execute(
        sqlalchemy.select(
            hours.station_id,
            calendar.paris_hour,
            working_day,
            sqlalchemy.func.sum(hours.pickups),
            sqlalchemy.func.sum(hours.readings_got - hours.readings_empty),
            sqlalchemy.func.sum(hours.returns),
            sqlalchemy.func.sum(hours.readings_got - hours.readings_full),
        )
        .join_from(hours, _CALENDAR_HOURS, calendar.ts == hours.ts)
        .where(
            hours.station_id.in_(station_ids),
            hours.ts <= as_of,
            hours.flow_marks == FLOW_MARKS_IN_AN_HOUR,
            hours.marks_out_of_service == 0,
        )
        .group_by(hours.station_id, calendar.paris_hour, working_day)
    )

    def per_hour(riders: float | None, minutes: float | None) -> float | None:
        """Riders per served hour, or None when too few minutes were served to say."""
        if riders is None or minutes is None or minutes < MIN_SERVED_MINUTES:
            return None
        # Postgres adds BIGINTs up as NUMERIC, which arrives as a Decimal.
        return 60 * float(riders) / float(minutes)

    return {
        (station_id, paris_hour, is_working_day): UsualHour(
            pickups=per_hour(pickups, bike_minutes), returns=per_hour(returns, dock_minutes)
        )
        for station_id, paris_hour, is_working_day, pickups, bike_minutes, returns, dock_minutes in found
    }


async def real_hours(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station_ids: Sequence[int],
    hour_ends: Sequence[datetime.datetime],
) -> dict[tuple[int, datetime.datetime], StationHour]:
    """The `station_hourly` rows of the given stations and hours, by (station, hour end)."""
    found = await session.scalars(
        sqlalchemy.select(StationHour).where(
            StationHour.station_id.in_(station_ids), StationHour.ts.in_(hour_ends)
        )
    )
    return {(row.station_id, row.ts): row for row in found}


async def calendar_hours(
    session: sqlalchemy.ext.asyncio.AsyncSession, hour_ends: Sequence[datetime.datetime]
) -> dict[datetime.datetime, CalendarHour]:
    """The Paris calendar of each hour in `hour_ends` (an hour is named by its END, in UTC).

    The calendar is known ahead of time, so this read has no "as of".
    """
    hours = _CALENDAR_HOURS.c
    found = await session.execute(
        sqlalchemy.select(hours.ts, hours.paris_date, hours.paris_hour, hours.day_type).where(
            hours.ts.in_(hour_ends)
        )
    )
    return {
        ts: CalendarHour(
            paris_date=paris_date,
            paris_hour=paris_hour,
            working_day=day_type == DayType.WORKING_DAY,
        )
        for ts, paris_date, paris_hour, day_type in found
    }
