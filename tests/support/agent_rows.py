"""Row builders the agent's tests share: collector rows as the live jobs would have written them."""

import datetime
import decimal
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import sqlalchemy.ext.asyncio

from velib.agent.tables import (
    MIDDLE,
    Forecast,
    ForecastRun,
    ForecastRunStatus,
    RunKind,
    Source,
    Target,
)
from velib.shared import database
from velib.shared.database_tables import Base, CalendarDay, DayType

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Row = dict[str, Any]


def utc(month: int, day: int, hour: int = 0, minute: int = 0) -> datetime.datetime:
    """A time in 2026, in UTC."""
    return datetime.datetime(2026, month, day, hour, minute, tzinfo=UTC)


async def save(session_factory: SessionFactory, model: type[Base], rows: Sequence[Row]) -> None:
    """Upsert `rows` into `model`'s table."""
    async with session_factory() as session, session.begin():
        await database.upsert(session, model, rows)


def calendar_day(date: datetime.date, day_type: DayType | None = None) -> Row:
    """A `calendar_days` row; by default a working day, a Saturday or a Sunday by the date."""
    by_weekday = {5: DayType.SATURDAY, 6: DayType.SUNDAY_OR_HOLIDAY}
    return {
        "day": date,
        "day_type": day_type or by_weekday.get(date.weekday(), DayType.WORKING_DAY),
        "is_public_holiday": False,
        "is_school_holiday": False,
        "holiday_name": None,
        "school_holiday_name": None,
    }


async def save_calendar(
    session_factory: SessionFactory,
    first: datetime.date,
    days: int,
    holidays: Sequence[datetime.date] = (),
) -> None:
    """Save `days` calendar days from `first`; each of `holidays` counts as a Sunday."""
    dates = [first + datetime.timedelta(days=offset) for offset in range(days)]
    await save(
        session_factory,
        CalendarDay,
        [
            calendar_day(date, DayType.SUNDAY_OR_HOLIDAY if date in holidays else None)
            for date in dates
        ],
    )


def station_hour(station_id: int, ts: datetime.datetime, **changed: object) -> Row:
    """A `station_hourly` row for a quiet, fully seen hour of an open station (`ts` is its END)."""
    return {
        "station_id": station_id,
        "ts": ts,
        "flow_marks": 4,
        "pickups": 0,
        "returns": 0,
        "truck_in": 0,
        "truck_out": 0,
        "status_marks": 4,
        "readings_got": 60,
        "readings_empty": 0,
        "readings_full": 0,
        "bikes": 10,
        "docks": 10,
        "mechanical": 6,
        "ebikes": 4,
        "is_installed": True,
        "is_renting": True,
        "is_returning": True,
        "is_dead": False,
        "marks_out_of_service": 0,
    } | changed


def station_status(station_id: int, ts: datetime.datetime, **changed: object) -> Row:
    """A `station_status_15min` row for an open station that holds 7 bikes in 20 docks."""
    return {
        "station_id": station_id,
        "ts": ts,
        "reading_at": ts - datetime.timedelta(seconds=40),
        "bikes": 7,
        "docks": 13,
        "mechanical": 4,
        "ebikes": 3,
        "is_installed": True,
        "is_renting": True,
        "is_returning": True,
        "last_reported": ts - datetime.timedelta(minutes=2),
        "is_dead": False,
        "readings_got": 15,
        "readings_empty": 0,
        "readings_full": 0,
    } | changed


def stepping_clock(start: datetime.datetime) -> Callable[[], datetime.datetime]:
    """A clock for tests: each call returns a time one second after the last."""
    ticks = iter(range(1_000_000))
    return lambda: start + datetime.timedelta(seconds=next(ticks))


def forecast_run(run_id: uuid.UUID, as_of: datetime.datetime, **changed: object) -> Row:
    """An `agent.forecast_runs` row of a Timestral run that ended well."""
    return {
        "forecast_run_id": run_id,
        "source": Source.TIMESTRAL,
        "model": "same_hour_same_kind_of_day",
        "settings": {},
        "as_of": as_of,
        "run_kind": RunKind.LIVE,
        "label": None,
        "started_at": as_of,
        "finished_at": as_of,
        "status": ForecastRunStatus.OK,
    } | changed


def forecast_row_values(
    run: Row,
    station_id: int,
    target: Target,
    values: Mapping[datetime.datetime, float],
    level: decimal.Decimal = MIDDLE,
) -> list[Row]:
    """The `agent.forecasts` rows of one station, target and level: hour end -> value."""
    last_ended = run["as_of"].replace(minute=0, second=0, microsecond=0)
    return [
        {
            "forecast_run_id": run["forecast_run_id"],
            "source": run["source"],
            "as_of": run["as_of"],
            "run_kind": run["run_kind"],
            "station_id": station_id,
            "target": target,
            "target_ts": hour_end,
            "hours_ahead": (hour_end - last_ended) // HOUR,
            "level": level,
            "value": value,
        }
        for hour_end, value in values.items()
    ]


async def save_forecast(
    session_factory: SessionFactory,
    run: Row,
    riders: Mapping[int, tuple[Sequence[float], Sequence[float]]],
    hour_ends: Sequence[datetime.datetime],
    level: decimal.Decimal = MIDDLE,
) -> None:
    """Save `run` and, per station, its (pickups, returns) for `hour_ends` at `level`."""
    rows = []
    for station_id, (pickups, returns) in riders.items():
        rows += forecast_row_values(
            run, station_id, Target.PICKUPS, dict(zip(hour_ends, pickups, strict=True)), level
        )
        rows += forecast_row_values(
            run, station_id, Target.RETURNS, dict(zip(hour_ends, returns, strict=True)), level
        )
    await save(session_factory, ForecastRun, [run])
    await save(session_factory, Forecast, rows)


def day(
    first_pickups: Sequence[float], first_returns: Sequence[float], hours: int = 14
) -> tuple[list[float], list[float]]:
    """A day's (pickups, returns) per hour: the given first hours, then quiet hours."""
    return (
        [*first_pickups, *[0.0] * (hours - len(first_pickups))],
        [*first_returns, *[0.0] * (hours - len(first_returns))],
    )
