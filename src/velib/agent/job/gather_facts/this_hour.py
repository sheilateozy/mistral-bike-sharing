"""What the job reads from the database for one clock t, as the database stood at t.

Every read takes only rows stamped at or before t (an hourly row is stamped at
the END of its hour, a forecast run at its clock, a weather forecast at the time
it was fetched), so a replay of a past hour reads what a live run would have
read then. The job reads with its own login, not through the agent's views.
"""

import collections
import datetime
import decimal
import uuid
from collections.abc import Sequence
from typing import Any, Final, NamedTuple

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent import tables
from velib.agent.job.choose_stations import abnormal_trips, riders_turned_away
from velib.shared.database_tables import Station, StationHour, WeatherForecast

type Session = sqlalchemy.ext.asyncio.AsyncSession

HOUR: Final = datetime.timedelta(hours=1)
STEPS: Final = 3
# How far back "hours since the last pick-up or return" looks; older reads as unknown.
LAST_TRIP_LOOKBACK: Final = datetime.timedelta(days=30)
# An hourly weather value is built from four 15-minute steps.
WEATHER_STEPS: Final = 4

_WEATHER_POINTS: Final = sqlalchemy.table(
    "station_weather_point",
    sqlalchemy.column("station_id", sqlalchemy.BigInteger),
    sqlalchemy.column("point", sqlalchemy.SmallInteger),
)


async def forecast_run(
    session: Session, as_of: datetime.datetime, *, live_only: bool
) -> tables.ForecastRun | None:
    """The finished Timestral run made at `as_of`, or None.

    A live job uses live runs only. A replay prefers a live run at that clock and
    otherwise takes the newest replay run, as the agent's views do.
    """
    query = sqlalchemy.select(tables.ForecastRun).where(
        tables.ForecastRun.as_of == as_of,
        tables.ForecastRun.source == tables.Source.TIMESTRAL,
        tables.ForecastRun.status == tables.ForecastRunStatus.OK,
    )
    if live_only:
        query = query.where(tables.ForecastRun.run_kind == tables.RunKind.LIVE)
    query = query.order_by(
        (tables.ForecastRun.run_kind == tables.RunKind.LIVE).desc(),
        tables.ForecastRun.started_at.desc(),
    ).limit(1)
    return await session.scalar(query)


type Levels = dict[decimal.Decimal, float]
# station -> target -> three steps of levels
type RunLevels = dict[int, dict[str, list[Levels]]]


async def forecast_levels(
    session: Session, forecast_run_id: uuid.UUID, station_ids: Sequence[int]
) -> RunLevels:
    """Every level of steps 1 to 3 of one run, per station and target.

    A station or target with a step missing, or a step with fewer than the 21
    levels, is left out, so the caller treats it as having no forecast.
    """
    rows = await session.execute(
        sqlalchemy.select(
            tables.Forecast.station_id,
            tables.Forecast.target,
            tables.Forecast.hours_ahead,
            tables.Forecast.level,
            tables.Forecast.value,
        ).where(
            tables.Forecast.forecast_run_id == forecast_run_id,
            tables.Forecast.station_id.in_(station_ids),
            tables.Forecast.hours_ahead <= STEPS,
        )
    )
    found: dict[tuple[int, str, int], Levels] = collections.defaultdict(dict)
    for station_id, target, step, level, value in rows:
        found[station_id, target, step][level] = value
    result: RunLevels = {}
    for station_id in station_ids:
        targets = {}
        for target in tables.Target:
            steps = [found.get((station_id, target, step), {}) for step in range(1, STEPS + 1)]
            if all(set(levels) == set(tables.KNOTS) for levels in steps):
                targets[str(target)] = steps
        if len(targets) == len(tables.Target):
            result[station_id] = targets
    return result


async def hourly_rows(
    session: Session, station_ids: Sequence[int], hour_ends: Sequence[datetime.datetime]
) -> dict[tuple[int, datetime.datetime], StationHour]:
    """The `station_hourly` rows of these stations and hours, by (station, hour end)."""
    found = await session.scalars(
        sqlalchemy.select(StationHour).where(
            StationHour.station_id.in_(station_ids), StationHour.ts.in_(hour_ends)
        )
    )
    return {(row.station_id, row.ts): row for row in found}


class Place(NamedTuple):
    """A station's name, where it is, and its Vélib' code, as `public.stations` gives them."""

    name: str
    latitude: float
    longitude: float
    station_code: str


async def station_places(session: Session, station_ids: Sequence[int]) -> dict[int, Place]:
    """Each station's name, place and code; a station with no row is absent."""
    found = await session.execute(
        sqlalchemy.select(
            Station.station_id,
            Station.name,
            Station.latitude,
            Station.longitude,
            Station.station_code,
        ).where(Station.station_id.in_(station_ids))
    )
    return {
        station_id: Place(name, latitude, longitude, station_code)
        for station_id, name, latitude, longitude, station_code in found
    }


async def hours_since_last_trip(
    session: Session, station_ids: Sequence[int], clock: datetime.datetime
) -> dict[int, int]:
    """Whole hours from the end of each station's last hour with a pick-up or return to `clock`.

    0 means the hour ending at the clock had one. A station with none in the last
    30 days is absent.
    """
    found = await session.execute(
        sqlalchemy.select(StationHour.station_id, sqlalchemy.func.max(StationHour.ts))
        .where(
            StationHour.station_id.in_(station_ids),
            StationHour.ts <= clock,
            StationHour.ts > clock - LAST_TRIP_LOOKBACK,
            (
                sqlalchemy.func.coalesce(StationHour.pickups, 0)
                + sqlalchemy.func.coalesce(StationHour.returns, 0)
            )
            > 0,
        )
        .group_by(StationHour.station_id)
    )
    return {
        station_id: round((clock - last).total_seconds() // HOUR.total_seconds())
        for station_id, last in found
    }


class WeatherStep:
    """One hour of the weather forecast: its end, worst code, rain, mean temperature and wind."""

    def __init__(
        self,
        hour_end: datetime.datetime,
        code: int | None,
        rain_mm: float | None,
        temperature_c: float | None,
        wind_kmh: float | None,
    ) -> None:
        """Keep the hour's values as given."""
        self.hour_end = hour_end
        self.code = code
        self.rain_mm = rain_mm
        self.temperature_c = temperature_c
        self.wind_kmh = wind_kmh


def _mean(values: list[Any]) -> float | None:
    """The mean of the values that are there, or None if none are."""
    known = [value for value in values if value is not None]
    return sum(known) / len(known) if known else None


async def weather_ahead(
    session: Session, station_ids: Sequence[int], clock: datetime.datetime
) -> dict[int, list[WeatherStep]]:
    """The newest weather forecast fetched at or before `clock`, for the hours t+1 to t+3.

    Per station, through its nearest grid point. An hour is built from its four
    15-minute steps: the mean temperature and wind, the total rain, the highest
    weather code. An hour with fewer than four steps is left out.
    """
    found = await session.execute(
        sqlalchemy.select(_WEATHER_POINTS.c.station_id, _WEATHER_POINTS.c.point).where(
            _WEATHER_POINTS.c.station_id.in_(station_ids)
        )
    )
    points: dict[int, int] = dict(found.all())
    if not points:
        return {}
    fetched_at = await session.scalar(
        sqlalchemy.select(sqlalchemy.func.max(WeatherForecast.fetched_at)).where(
            WeatherForecast.point.in_(set(points.values())), WeatherForecast.fetched_at <= clock
        )
    )
    if fetched_at is None:
        return {}
    steps = (
        await session.execute(
            sqlalchemy.select(
                WeatherForecast.point,
                WeatherForecast.target_time,
                WeatherForecast.weather_code,
                WeatherForecast.precipitation_mm,
                WeatherForecast.temperature_c,
                WeatherForecast.wind_speed_kmh,
            ).where(
                WeatherForecast.point.in_(set(points.values())),
                WeatherForecast.fetched_at == fetched_at,
                WeatherForecast.target_time > clock,
                WeatherForecast.target_time <= clock + STEPS * HOUR,
            )
        )
    ).all()
    by_point_hour: dict[tuple[int, datetime.datetime], list[Any]] = collections.defaultdict(list)
    for step in steps:
        # A step at 14:15, 14:30, 14:45 or 15:00 belongs to the hour that ends at 15:00.
        hours = -(-(step.target_time - clock).total_seconds() // HOUR.total_seconds())
        by_point_hour[step.point, clock + HOUR * hours].append(step)
    per_point: dict[int, list[WeatherStep]] = collections.defaultdict(list)
    for (point, hour_end), of_hour in sorted(by_point_hour.items()):
        if len(of_hour) != WEATHER_STEPS:
            continue
        codes = [step.weather_code for step in of_hour if step.weather_code is not None]
        rain = [step.precipitation_mm for step in of_hour if step.precipitation_mm is not None]
        per_point[point].append(
            WeatherStep(
                hour_end=hour_end,
                code=max(codes, default=None),
                rain_mm=sum(rain) if rain else None,
                temperature_c=_mean([step.temperature_c for step in of_hour]),
                wind_kmh=_mean([step.wind_speed_kmh for step in of_hour]),
            )
        )
    return {station_id: per_point.get(point, []) for station_id, point in points.items()}


def station_now(
    station_id: int, row: StationHour | None, levels: RunLevels
) -> riders_turned_away.StationNow:
    """The need list's input for one station: its row ending at t and the forecast made at t."""
    of_station = levels.get(station_id)
    return riders_turned_away.StationNow(
        station_id=station_id,
        bikes=row.bikes if row is not None else None,
        free_docks=row.docks if row is not None else None,
        forecast=(
            riders_turned_away.Forecast(
                bikes=of_station[tables.Target.BIKES_AVAILABLE],
                pickups=of_station[tables.Target.PICKUPS],
                returns=of_station[tables.Target.RETURNS],
            )
            if of_station is not None
            else None
        ),
    )


def trigger_window(
    station_id: int,
    clock: datetime.datetime,
    rows: dict[tuple[int, datetime.datetime], StationHour],
    levels: RunLevels | None,
) -> abnormal_trips.Window:
    """The trigger's input for one station: the three hours ending at `clock`, and the run made 3h before.

    `rows` must hold the hours ending at clock-2h, clock-1h and clock; `levels`
    is the run made at clock-3h, or None if there is none.
    """
    hours = []
    for back in (2, 1, 0):
        row = rows.get((station_id, clock - back * HOUR))
        hours.append(
            abnormal_trips.HourTrips(pickups=row.pickups, returns=row.returns)
            if row is not None
            else None
        )
    of_station = (levels or {}).get(station_id)
    return abnormal_trips.Window(
        hours=hours,
        forecast=(
            abnormal_trips.TripsForecast(
                pickups=of_station[tables.Target.PICKUPS],
                returns=of_station[tables.Target.RETURNS],
            )
            if of_station is not None
            else None
        ),
    )
