"""Builds Timestral's input series for a set of stations, as they stood at one moment.

Everything here answers one question: what did we know at `as_of`? The builder
reads only hours that had ended at `as_of` and only weather forecasts fetched at
or before it, so a replay of a past night sees what the live run saw that night.

All times are UTC. An hour is named by its END, like `ts` in the hourly tables.
"""

import dataclasses
import datetime
import enum
from collections.abc import Mapping, Sequence
from typing import Final

import numpy
import numpy.typing
import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib.shared.database_tables import TIMESTAMPTZ, NetworkHour

type FloatArray = numpy.typing.NDArray[numpy.float64]

# How far ahead one forecast reaches, in hourly steps.
HORIZON_HOURS: Final = 24
HOUR: Final = datetime.timedelta(hours=1)
# A station counts as shut in an hour when it was out of service at this many of the
# hour's four checks or more: half a full hour. The model view hides an hour at half
# of the checks it has, so for an hour with fewer than four checks the two can differ.
SHUT_MARKS: Final = 2
# An hourly weather forecast is built from 15-minute steps. With fewer than all four,
# the hour's rain total would be short.
_STEPS_IN_AN_HOUR: Final = 4

# The views this module reads. Views have no model class, so each is declared here
# with only the columns used. `station_hourly_model` applies the hidden-hour rule.
_MODEL_HOURS: Final = sqlalchemy.table(
    "station_hourly_model",
    sqlalchemy.column("station_id", sqlalchemy.BigInteger),
    sqlalchemy.column("ts", TIMESTAMPTZ),
    sqlalchemy.column("pickups_model", sqlalchemy.Float),
    sqlalchemy.column("returns_model", sqlalchemy.Float),
    sqlalchemy.column("bikes", sqlalchemy.Integer),
    sqlalchemy.column("marks_out_of_service", sqlalchemy.SmallInteger),
    sqlalchemy.column("neighbour_readings_empty", sqlalchemy.Integer),
    sqlalchemy.column("neighbour_readings_full", sqlalchemy.Integer),
    sqlalchemy.column("neighbours_out_of_service", sqlalchemy.Integer),
)
_CALENDAR_HOURS: Final = sqlalchemy.table(
    "calendar_hourly",
    sqlalchemy.column("ts", TIMESTAMPTZ),
    sqlalchemy.column("weekday", sqlalchemy.SmallInteger),
    sqlalchemy.column("is_public_holiday", sqlalchemy.Boolean),
    sqlalchemy.column("is_school_holiday", sqlalchemy.Boolean),
)
_WEATHER_POINTS: Final = sqlalchemy.table(
    "station_weather_point",
    sqlalchemy.column("station_id", sqlalchemy.BigInteger),
    sqlalchemy.column("point", sqlalchemy.SmallInteger),
)
_WEATHER_FORECASTS: Final = sqlalchemy.table(
    "weather_forecasts_hourly",
    sqlalchemy.column("fetched_at", TIMESTAMPTZ),
    sqlalchemy.column("point", sqlalchemy.SmallInteger),
    sqlalchemy.column("ts", TIMESTAMPTZ),
    sqlalchemy.column("steps", sqlalchemy.SmallInteger),
    sqlalchemy.column("precipitation_mm", sqlalchemy.Float),
    sqlalchemy.column("temperature_c", sqlalchemy.Float),
    sqlalchemy.column("wind_speed_kmh", sqlalchemy.Float),
)


class CovariateGroup(enum.StrEnum):
    """A set of covariate rows that the evals switch off together."""

    CALENDAR = "calendar"
    WEATHER = "weather"
    CLOSURES = "closures"
    PAST_SERIES = "past_series"


# The rows of each group, by name. The first three groups are "known" covariates: they
# have values for the hours to forecast too. The last is "past": it stops at `as_of`.
GROUP_ROWS: Final[Mapping[CovariateGroup, tuple[str, ...]]] = {
    CovariateGroup.CALENDAR: ("is_weekend", "is_public_holiday", "is_school_holiday"),
    CovariateGroup.WEATHER: ("precipitation_mm", "temperature_c", "wind_speed_kmh"),
    CovariateGroup.CLOSURES: ("station_shut", "neighbours_shut"),
    CovariateGroup.PAST_SERIES: (
        "network_pickups",
        "neighbour_minutes_empty",
        "neighbour_minutes_full",
    ),
}


@dataclasses.dataclass(frozen=True, eq=False)
class ForecastInputs:
    """What Timestral is given for one forecast run. NaN means "not known", never zero.

    Attributes:
        as_of: The run's clock. Nothing stamped after it is in here.
        station_ids: The stations, in the order of every array's first axis.
        hours: The history hours, oldest first, with no hour left out.
        target_hours: The hours to forecast, straight after `hours`: `HORIZON_HOURS` unless
            the caller asked for another number.
        pickups: Riders' pick-ups per hour, shaped (stations, history). Scaled to a
            full hour, and NaN for a hidden hour, as `station_hourly_model` gives them.
        returns: The same for returns.
        bikes: Bikes available at the end of each hour, shaped (stations, history).
        known: Covariate rows by name, each shaped (stations, history + horizon).
        past: Covariate rows by name, each shaped (stations, history).
    """

    as_of: datetime.datetime
    station_ids: tuple[int, ...]
    hours: tuple[datetime.datetime, ...]
    target_hours: tuple[datetime.datetime, ...]
    pickups: FloatArray
    returns: FloatArray
    bikes: FloatArray
    known: Mapping[str, FloatArray]
    past: Mapping[str, FloatArray]


async def build_inputs(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station_ids: Sequence[int],
    as_of: datetime.datetime,
    horizon_hours: int = HORIZON_HOURS,
) -> ForecastInputs:
    """Read what was known at `as_of` about `station_ids` and lay it out for Timestral.

    `horizon_hours` is how many hours after the history are forecast: the length
    of `target_hours` and of the known covariates' future part.

    History starts at the oldest hourly row any of the stations has, and ends at the
    last hour that had ended at `as_of`: an hour ending exactly at `as_of` is in.
    The closure rows keep that last hour's value
    through the hours to forecast: a station shut at run time is taken to stay shut.

    Raises:
        ValueError: `as_of` has no time zone, or a station has no hourly row by then.
    """
    if as_of.tzinfo is None:
        raise ValueError("as_of needs a time zone")
    as_of = as_of.astimezone(datetime.UTC)
    last_hour = as_of.replace(minute=0, second=0, microsecond=0)

    hour_rows = (
        await session.execute(
            sqlalchemy.select(_MODEL_HOURS).where(
                _MODEL_HOURS.c.station_id.in_(station_ids), _MODEL_HOURS.c.ts <= as_of
            )
        )
    ).all()
    without_history = sorted(set(station_ids) - {row.station_id for row in hour_rows})
    if without_history:
        raise ValueError(f"no hourly row at or before {as_of.isoformat()} for {without_history}")
    first_hour = min(row.ts for row in hour_rows)
    history = int((last_hour - first_hour) / HOUR) + 1
    every_hour = tuple(first_hour + HOUR * step for step in range(history + horizon_hours))
    place = {hour: index for index, hour in enumerate(every_hour)}
    station = {station_id: index for index, station_id in enumerate(station_ids)}

    def blank(length: int) -> FloatArray:
        return numpy.full((len(station_ids), length), numpy.nan)

    pickups, returns, bikes = blank(history), blank(history), blank(history)
    neighbours_empty, neighbours_full = blank(history), blank(history)
    shut, neighbours_shut = blank(len(every_hour)), blank(len(every_hour))
    for row in hour_rows:
        at = station[row.station_id], place[row.ts]
        pickups[at] = _number(row.pickups_model)
        returns[at] = _number(row.returns_model)
        bikes[at] = _number(row.bikes)
        neighbours_empty[at] = row.neighbour_readings_empty
        neighbours_full[at] = row.neighbour_readings_full
        shut[at] = row.marks_out_of_service >= SHUT_MARKS
        neighbours_shut[at] = row.neighbours_out_of_service
    shut[:, history:] = shut[:, history - 1 : history]
    neighbours_shut[:, history:] = neighbours_shut[:, history - 1 : history]

    network = blank(history)
    for row in await session.execute(
        sqlalchemy.select(NetworkHour.ts, NetworkHour.pickups).where(
            NetworkHour.ts >= first_hour, NetworkHour.ts <= as_of
        )
    ):
        network[:, place[row.ts]] = row.pickups

    return ForecastInputs(
        as_of=as_of,
        station_ids=tuple(station_ids),
        hours=every_hour[:history],
        target_hours=every_hour[history:],
        pickups=pickups,
        returns=returns,
        bikes=bikes,
        known={
            **await _calendar_rows(session, every_hour, len(station_ids)),
            **await _weather_rows(session, station, place, as_of),
            "station_shut": shut,
            "neighbours_shut": neighbours_shut,
        },
        past={
            "network_pickups": network,
            "neighbour_minutes_empty": neighbours_empty,
            "neighbour_minutes_full": neighbours_full,
        },
    )


def _number(value: float | None) -> float:
    """A database value as a float, with NULL as NaN."""
    return numpy.nan if value is None else float(value)


async def _calendar_rows(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    every_hour: Sequence[datetime.datetime],
    stations: int,
) -> dict[str, FloatArray]:
    """The three 0-or-1 calendar rows for `every_hour`, the same for each station.

    They are 0-or-1 rows and not one day-of-week code, because Timestral reads a
    covariate's numbers as sizes: a code from 0 to 6 would make Sunday "six times Monday".
    """
    rows = numpy.full((3, len(every_hour)), numpy.nan)
    place = {hour: index for index, hour in enumerate(every_hour)}
    for row in await session.execute(
        sqlalchemy.select(_CALENDAR_HOURS).where(
            _CALENDAR_HOURS.c.ts >= every_hour[0], _CALENDAR_HOURS.c.ts <= every_hour[-1]
        )
    ):
        saturday = 6  # `weekday` runs from 1 on Monday to 7 on Sunday
        rows[:, place[row.ts]] = (
            row.weekday >= saturday,
            row.is_public_holiday,
            row.is_school_holiday,
        )
    names = GROUP_ROWS[CovariateGroup.CALENDAR]
    return {name: numpy.tile(rows[index], (stations, 1)) for index, name in enumerate(names)}


async def _weather_rows(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station: Mapping[int, int],
    place: Mapping[datetime.datetime, int],
    as_of: datetime.datetime,
) -> dict[str, FloatArray]:
    """The weather forecast as it was issued, for each station's grid point and each hour.

    An hour gets the newest forecast fetched at or before `as_of` and no later than the hour's
    own start. So a past hour holds what was forecast just before it, never the weather
    that was measured, and the row means the same thing on both sides of `as_of`.
    Only forecasts built from all four of an hour's 15-minute steps count.
    """
    points = (
        await session.execute(
            sqlalchemy.select(_WEATHER_POINTS).where(_WEATHER_POINTS.c.station_id.in_(station))
        )
    ).all()
    forecasts = _WEATHER_FORECASTS
    newest_first = (
        sqlalchemy.select(forecasts)
        .ext(sqlalchemy.dialects.postgresql.distinct_on(forecasts.c.point, forecasts.c.ts))
        .where(
            forecasts.c.point.in_({row.point for row in points}),
            forecasts.c.steps == _STEPS_IN_AN_HOUR,
            forecasts.c.fetched_at <= as_of,
            forecasts.c.fetched_at <= forecasts.c.ts - HOUR,
            forecasts.c.ts >= min(place),
            forecasts.c.ts <= max(place),
        )
        .order_by(forecasts.c.point, forecasts.c.ts, forecasts.c.fetched_at.desc())
    )
    names = GROUP_ROWS[CovariateGroup.WEATHER]
    by_point: dict[int, FloatArray] = {
        row.point: numpy.full((len(names), len(place)), numpy.nan) for row in points
    }
    for row in await session.execute(newest_first):
        by_point[row.point][:, place[row.ts]] = [_number(getattr(row, name)) for name in names]
    rows = {name: numpy.full((len(station), len(place)), numpy.nan) for name in names}
    for point_row in points:
        for index, name in enumerate(names):
            rows[name][station[point_row.station_id]] = by_point[point_row.point][index]
    return rows
