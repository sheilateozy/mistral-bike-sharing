"""The hourly views: the Paris calendar per hour, hourly weather, and the model-ready rows."""

import datetime
from collections.abc import Sequence
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.shared import database
from velib.shared.database_tables import (
    Base,
    CalendarDay,
    NetworkHour,
    Station,
    StationHour,
    StationNeighboursHour,
    WeatherActual,
    WeatherForecast,
)

UTC = datetime.UTC
QUARTER = datetime.timedelta(minutes=15)
GODARD = 213688169
NATION = 4294967301

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Row = dict[str, Any]


def at(hour: int, minute: int = 0, day: int = 12) -> datetime.datetime:
    """A time in December 2026, in UTC."""
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=UTC)


async def save(session_factory: SessionFactory, model: type[Base], rows: Sequence[Row]) -> None:
    """Upsert `rows` into `model`'s table."""
    async with session_factory() as session, session.begin():
        await database.upsert(session, model, rows)


async def ask(session_factory: SessionFactory, sql: str, **values: object) -> list[Row]:
    """The rows a query gives, as dicts."""
    async with session_factory() as session:
        found = await session.execute(sqlalchemy.text(sql), values)
        return [dict(row) for row in found.mappings()]


def day(date: datetime.date, day_type: str = "working_day", **changed: object) -> Row:
    """A `calendar_days` row for an ordinary day."""
    return {
        "day": date,
        "day_type": day_type,
        "is_public_holiday": False,
        "is_school_holiday": False,
        "holiday_name": None,
        "school_holiday_name": None,
    } | changed


def station_hour(station_id: int, ts: datetime.datetime, **changed: object) -> Row:
    """A `station_hourly` row: a full hour of 60 readings, never empty and never full."""
    return {
        "station_id": station_id,
        "ts": ts,
        "flow_marks": 4,
        "pickups": 18,
        "returns": 12,
        "truck_in": 0,
        "truck_out": 0,
        "status_marks": 4,
        "readings_got": 60,
        "readings_empty": 0,
        "readings_full": 0,
        "bikes": 5,
        "docks": 20,
        "mechanical": 3,
        "ebikes": 2,
        "is_installed": True,
        "is_renting": True,
        "is_returning": True,
        "is_dead": False,
        "marks_out_of_service": 0,
    } | changed


def weather(point: int, target_time: datetime.datetime, **changed: object) -> Row:
    """The weather columns `weather_actuals` and `weather_forecasts` share, for one 15-minute step."""
    return {
        "point": point,
        "target_time": target_time,
        "latitude": 48.85,
        "longitude": 2.35,
        "temperature_c": 10.0,
        "apparent_temperature_c": None,
        "precipitation_mm": 0.0,
        "rain_mm": 0.0,
        "snowfall_cm": None,
        "wind_speed_kmh": 10.0,
        "wind_gusts_kmh": 20.0,
        "relative_humidity_pct": None,
        "cloud_cover_pct": None,
        "weather_code": None,
        "is_day": None,
    } | changed


def forecast(
    fetched_at: datetime.datetime, point: int, target_time: datetime.datetime, **changed: object
) -> Row:
    """A `weather_forecasts` row."""
    return weather(point, target_time, **changed) | {
        "fetched_at": fetched_at,
        "precipitation_probability_pct": changed.get("precipitation_probability_pct"),
    }


async def test_an_hour_belongs_to_the_paris_day_and_clock_hour_it_starts_in(
    session_factory: SessionFactory,
) -> None:
    await save(
        session_factory,
        CalendarDay,
        [
            day(datetime.date(2026, 12, 24), is_school_holiday=True),
            day(
                datetime.date(2026, 12, 25),
                "sunday_or_holiday",
                is_public_holiday=True,
                is_school_holiday=True,
            ),
        ],
    )

    # Paris is UTC+1 in December. The hour that ends at 23:00 UTC ran from 23:00 to
    # midnight in Paris on the 24th; the next one is the first hour of Christmas Day.
    found = await ask(
        session_factory,
        "SELECT * FROM calendar_hourly WHERE ts IN (:last_of_eve, :first_of_christmas) ORDER BY ts",
        last_of_eve=at(23, day=24),
        first_of_christmas=at(0, day=25),
    )

    assert found == [
        {
            "ts": at(23, day=24),
            "paris_date": datetime.date(2026, 12, 24),
            "paris_hour": 23,
            "weekday": 4,  # a Thursday
            "day_type": "working_day",
            "is_public_holiday": False,
            "is_school_holiday": True,
        },
        {
            "ts": at(0, day=25),
            "paris_date": datetime.date(2026, 12, 25),
            "paris_hour": 0,
            "weekday": 5,
            "day_type": "sunday_or_holiday",
            "is_public_holiday": True,
            "is_school_holiday": True,
        },
    ]


async def test_weekdays_run_from_1_on_monday_to_7_on_sunday(
    session_factory: SessionFactory,
) -> None:
    sunday, monday = datetime.date(2026, 12, 27), datetime.date(2026, 12, 28)
    await save(session_factory, CalendarDay, [day(sunday, "sunday_or_holiday"), day(monday)])

    found = await ask(
        session_factory, "SELECT DISTINCT paris_date, weekday FROM calendar_hourly ORDER BY 1"
    )

    assert found == [
        {"paris_date": sunday, "weekday": 7},
        {"paris_date": monday, "weekday": 1},
    ]


async def test_the_calendar_has_every_hour_of_every_listed_day_and_no_other(
    session_factory: SessionFactory,
) -> None:
    # An ordinary day, the day the clocks go forward (23 hours), the day they go
    # back (25 hours, with 02:00 twice), and nothing for the days in between.
    dates = [datetime.date(2026, 12, 24), datetime.date(2027, 3, 28), datetime.date(2027, 10, 31)]
    await save(session_factory, CalendarDay, [day(date) for date in dates])

    found = await ask(
        session_factory,
        "SELECT paris_date, count(*) AS hours, count(DISTINCT ts) AS instants,"
        " min(ts) AS first, max(ts) AS last,"
        " count(*) FILTER (WHERE paris_hour = 2) AS two_o_clocks"
        " FROM calendar_hourly GROUP BY paris_date ORDER BY paris_date",
    )

    assert found == [
        {
            "paris_date": dates[0],
            "hours": 24,
            "instants": 24,
            # Midnight to 01:00 in Paris ends at 00:00 UTC; the day's last hour ends at 23:00 UTC.
            "first": at(0, day=24),
            "last": at(23, day=24),
            "two_o_clocks": 1,
        },
        {
            "paris_date": dates[1],
            "hours": 23,
            "instants": 23,
            "first": datetime.datetime(2027, 3, 28, 0, tzinfo=UTC),
            "last": datetime.datetime(2027, 3, 28, 22, tzinfo=UTC),
            "two_o_clocks": 0,
        },
        {
            "paris_date": dates[2],
            "hours": 25,
            "instants": 25,
            "first": datetime.datetime(2027, 10, 30, 23, tzinfo=UTC),
            "last": datetime.datetime(2027, 10, 31, 23, tzinfo=UTC),
            "two_o_clocks": 2,
        },
    ]


@pytest.mark.parametrize(
    ("readings_got", "readings_empty", "expected"),
    [
        # The design's own example: 60 readings, 10 empty, 18 pickups seen in 50 minutes.
        (60, 10, 18 * 60 / 50),
        (60, 15, 18 * 60 / 45),  # exactly 45 minutes with a bike: still seen
        (60, 16, None),  # 44 minutes: a gap
        (60, 60, None),  # empty all hour
        (58, 0, 18.0),  # two readings missing, never empty: nothing to scale
        (58, 13, 18 * 58 / 45),
        (58, 14, None),  # a missing reading counts against the hour
        (44, 0, None),  # too few readings to say
        (0, 0, None),
    ],
)
async def test_pickups_are_scaled_when_a_bike_was_there_45_minutes_and_a_gap_otherwise(
    session_factory: SessionFactory,
    readings_got: int,
    readings_empty: int,
    expected: float | None,
) -> None:
    # The station was full all hour, so the returns are a gap whatever the pickups are.
    await save(
        session_factory,
        StationHour,
        [
            station_hour(
                GODARD,
                at(14),
                readings_got=readings_got,
                readings_empty=readings_empty,
                readings_full=readings_got,
            )
        ],
    )

    [found] = await ask(
        session_factory,
        "SELECT pickups, minutes_with_bike, pickups_model, returns_model FROM station_hourly_model",
    )

    assert found == {
        "pickups": 18,
        "minutes_with_bike": readings_got - readings_empty,
        "pickups_model": pytest.approx(expected),
        "returns_model": None,
    }


@pytest.mark.parametrize(
    ("readings_got", "readings_full", "expected"),
    [
        (60, 10, 12 * 60 / 50),
        (60, 15, 12 * 60 / 45),
        (60, 16, None),
        (58, 0, 12.0),
        (58, 13, 12 * 58 / 45),
        (58, 14, None),
    ],
)
async def test_returns_follow_the_same_rule_with_free_docks(
    session_factory: SessionFactory, readings_got: int, readings_full: int, expected: float | None
) -> None:
    # The station was empty all hour, so the pickups are a gap whatever the returns are.
    await save(
        session_factory,
        StationHour,
        [
            station_hour(
                GODARD,
                at(14),
                readings_got=readings_got,
                readings_empty=readings_got,
                readings_full=readings_full,
            )
        ],
    )

    [found] = await ask(
        session_factory,
        "SELECT returns, minutes_with_dock, returns_model, pickups_model FROM station_hourly_model",
    )

    assert found == {
        "returns": 12,
        "minutes_with_dock": readings_got - readings_full,
        "returns_model": pytest.approx(expected),
        "pickups_model": None,
    }


@pytest.mark.parametrize(
    ("flow_marks", "counts"),
    [(0, {"pickups": None, "returns": None}), (1, {}), (3, {})],
)
async def test_an_hour_missing_a_flow_row_is_a_gap(
    session_factory: SessionFactory, flow_marks: int, counts: Row
) -> None:
    # The station had a bike and a free dock all hour, but the counts cover only the
    # 15-minute rows that exist: a part of the hour must not pass for the whole hour.
    await save(
        session_factory,
        StationHour,
        [station_hour(GODARD, at(14), flow_marks=flow_marks, **counts)],
    )

    [found] = await ask(
        session_factory,
        "SELECT flow_marks, minutes_with_bike, pickups_model, returns_model"
        " FROM station_hourly_model",
    )

    assert found == {
        "flow_marks": flow_marks,
        "minutes_with_bike": 60,
        "pickups_model": None,
        "returns_model": None,
    }


@pytest.mark.parametrize(
    ("status_marks", "marks_out_of_service", "seen"),
    [
        (4, 0, True),
        (4, 1, True),  # closed at one check of four: the hour stays
        (4, 2, False),  # closed at half the checks
        (4, 3, False),
        (4, 4, False),  # closed all hour
        (3, 1, True),  # a third of the three checks that exist
        (3, 2, False),
        (2, 1, False),  # half of the two checks that exist
        (1, 1, False),
    ],
)
async def test_an_hour_closed_at_half_its_checks_or_more_is_a_gap(
    session_factory: SessionFactory, status_marks: int, marks_out_of_service: int, seen: bool
) -> None:
    # The station had a bike and a free dock at every reading, and all four flow rows
    # exist, so only the closure can hide the hour. A closed station rents nothing: its
    # counts are not what riders wanted.
    await save(
        session_factory,
        StationHour,
        [
            station_hour(
                GODARD,
                at(14),
                status_marks=status_marks,
                marks_out_of_service=marks_out_of_service,
            )
        ],
    )

    [found] = await ask(
        session_factory,
        "SELECT pickups, returns, marks_out_of_service, pickups_model, returns_model"
        " FROM station_hourly_model",
    )

    assert found == {
        "pickups": 18,
        "returns": 12,
        "marks_out_of_service": marks_out_of_service,
        "pickups_model": pytest.approx(18.0) if seen else None,
        "returns_model": pytest.approx(12.0) if seen else None,
    }


async def test_one_closed_check_of_four_does_not_change_the_scaling(
    session_factory: SessionFactory,
) -> None:
    # Empty for 10 of 60 readings and full for 12: scaled for those alone, as in an
    # open hour. The one closed check adds no scaling of its own.
    await save(
        session_factory,
        StationHour,
        [station_hour(GODARD, at(14), readings_empty=10, readings_full=12, marks_out_of_service=1)],
    )

    [found] = await ask(
        session_factory, "SELECT pickups_model, returns_model FROM station_hourly_model"
    )

    assert found == {
        "pickups_model": pytest.approx(18 * 60 / 50),
        "returns_model": pytest.approx(12 * 60 / 48),
    }


async def test_a_model_row_carries_the_covariates_of_its_station_and_hour(
    session_factory: SessionFactory,
) -> None:
    await save(session_factory, CalendarDay, [day(datetime.date(2026, 12, 12), "saturday")])
    await save(
        session_factory,
        StationHour,
        [
            station_hour(GODARD, at(14), bikes=7, docks=28, marks_out_of_service=1),
            # NATION has no neighbours row, and its hour has no network or calendar row.
            station_hour(NATION, at(14, day=20)),
        ],
    )
    await save(
        session_factory,
        NetworkHour,
        [
            {
                "ts": hour,
                "stations": stations,
                "flow_marks": 4 * stations,
                "pickups": pickups,
                "returns": pickups + 1,
                "truck_in": 0,
                "truck_out": 0,
            }
            for hour, stations, pickups in ((at(14), 1500, 4000), (at(15), 1400, 9999))
        ],
    )
    await save(
        session_factory,
        StationNeighboursHour,
        [
            {
                "station_id": station_id,
                "ts": hour,
                "neighbours": 3,
                "readings_got": got,
                "readings_empty": 25,
                "readings_full": 6,
                "neighbours_out_of_service": 1,
            }
            # The first is GODARD's; the others are another hour's and another station's.
            for station_id, hour, got in (
                (GODARD, at(14), 180),
                (GODARD, at(15), 1),
                (17, at(14), 2),
            )
        ],
    )

    found = await ask(session_factory, "SELECT * FROM station_hourly_model ORDER BY ts")

    assert found == [
        {
            "station_id": GODARD,
            "ts": at(14),
            "pickups": 18,
            "returns": 12,
            "flow_marks": 4,
            "minutes_with_bike": 60,
            "minutes_with_dock": 60,
            "pickups_model": 18.0,
            "returns_model": 12.0,
            "bikes": 7,
            "docks": 28,
            "marks_out_of_service": 1,
            "network_pickups": 4000,
            "network_returns": 4001,
            "network_stations": 1500,
            "neighbours": 3,
            "neighbour_readings_got": 180,
            "neighbour_readings_empty": 25,
            "neighbour_readings_full": 6,
            "neighbours_out_of_service": 1,
            # 14:00 UTC ends the hour that started at 14:00 in Paris.
            "paris_date": datetime.date(2026, 12, 12),
            "paris_hour": 14,
            "weekday": 6,
            "day_type": "saturday",
            "is_public_holiday": False,
            "is_school_holiday": False,
        },
        {
            "station_id": NATION,
            "ts": at(14, day=20),
            "pickups": 18,
            "returns": 12,
            "flow_marks": 4,
            "minutes_with_bike": 60,
            "minutes_with_dock": 60,
            "pickups_model": 18.0,
            "returns_model": 12.0,
            "bikes": 5,
            "docks": 20,
            "marks_out_of_service": 0,
            "network_pickups": None,
            "network_returns": None,
            "network_stations": None,
            # No neighbour within 300 metres is 0 neighbours, not an unknown.
            "neighbours": 0,
            "neighbour_readings_got": 0,
            "neighbour_readings_empty": 0,
            "neighbour_readings_full": 0,
            "neighbours_out_of_service": 0,
            "paris_date": None,
            "paris_hour": None,
            "weekday": None,
            "day_type": None,
            "is_public_holiday": None,
            "is_school_holiday": None,
        },
    ]


async def test_hourly_weather_is_built_from_the_four_steps_that_end_inside_the_hour(
    session_factory: SessionFactory,
) -> None:
    # 13:00 closes the hour before; 13:15 to 14:00 are the 14:00 hour; 14:15 opens the next.
    steps = [at(13), at(13, 15), at(13, 30), at(13, 45), at(14), at(14, 15)]
    await save(
        session_factory,
        WeatherActual,
        [
            weather(
                4,
                step,
                temperature_c=10.0 + index,
                precipitation_mm=0.1 * 2**index,
                rain_mm=0.1 * 2**index / 2,
                wind_speed_kmh=20.0 + 2 * index,
                wind_gusts_kmh=40.0 - (index - 3) ** 2,
            )
            for index, step in enumerate(steps)
        ]
        + [weather(7, at(14), temperature_c=-3.0)],
    )

    found = await ask(session_factory, "SELECT * FROM weather_actuals_hourly ORDER BY point, ts")

    assert found == [
        {
            "point": 4,
            "ts": at(13),
            "steps": 1,
            "temperature_c": 10.0,
            "precipitation_mm": pytest.approx(0.1),
            "rain_mm": pytest.approx(0.05),
            "wind_speed_kmh": 20.0,
            "wind_gusts_kmh": 31.0,
        },
        {
            "point": 4,
            "ts": at(14),
            "steps": 4,
            "temperature_c": pytest.approx(12.5),  # the mean of 11, 12, 13 and 14
            "precipitation_mm": pytest.approx(0.2 + 0.4 + 0.8 + 1.6),  # the hour's total
            "rain_mm": pytest.approx(0.1 + 0.2 + 0.4 + 0.8),
            "wind_speed_kmh": pytest.approx(25.0),  # the mean of 22, 24, 26 and 28
            "wind_gusts_kmh": 40.0,  # the strongest of 36, 39, 40 and 39
        },
        {
            "point": 4,
            "ts": at(15),
            "steps": 1,
            "temperature_c": 15.0,
            "precipitation_mm": pytest.approx(3.2),
            "rain_mm": pytest.approx(1.6),
            "wind_speed_kmh": 30.0,
            "wind_gusts_kmh": 36.0,
        },
        {
            "point": 7,
            "ts": at(14),
            "steps": 1,
            "temperature_c": -3.0,
            "precipitation_mm": 0.0,
            "rain_mm": 0.0,
            "wind_speed_kmh": 10.0,
            "wind_gusts_kmh": 20.0,
        },
    ]


async def test_a_forecast_hour_is_built_from_its_four_steps_like_the_weather_that_happened(
    session_factory: SessionFactory,
) -> None:
    fetched_at = at(9, 50)
    await save(
        session_factory,
        WeatherForecast,
        [
            forecast(
                fetched_at,
                4,
                step,
                temperature_c=11.0 + index,
                precipitation_mm=0.2 * 2**index,
                rain_mm=0.1 * 2**index,
                wind_speed_kmh=22.0 + 2 * index,
                wind_gusts_kmh=40.0 - (index - 2) ** 2,
                # Open-Meteo gives the chance of rain on the whole-hour step only.
                precipitation_probability_pct=70.0 if step == at(14) else None,
            )
            for index, step in enumerate([at(13, 15), at(13, 30), at(13, 45), at(14)])
        ],
    )

    found = await ask(session_factory, "SELECT * FROM weather_forecasts_hourly")

    assert found == [
        {
            "fetched_at": fetched_at,
            "point": 4,
            "ts": at(14),
            "steps": 4,
            "temperature_c": pytest.approx(12.5),  # the mean of 11, 12, 13 and 14
            "precipitation_mm": pytest.approx(0.2 + 0.4 + 0.8 + 1.6),  # the hour's total
            "rain_mm": pytest.approx(0.1 + 0.2 + 0.4 + 0.8),
            "wind_speed_kmh": pytest.approx(25.0),  # the mean of 22, 24, 26 and 28
            "wind_gusts_kmh": 40.0,  # the strongest of 36, 39, 40 and 39
            "precipitation_probability_pct": 70.0,
        }
    ]


# The query the table map gives for "the forecast as it stood at a moment": for each
# grid point and hour, the newest fetch at or before that moment that covers the whole hour.
FORECAST_AS_ISSUED = """
    SELECT DISTINCT ON (point, ts)
           point, ts, fetched_at, temperature_c, precipitation_mm, precipitation_probability_pct
    FROM weather_forecasts_hourly
    WHERE fetched_at <= :as_of AND steps = 4
    ORDER BY point, ts, fetched_at DESC
"""


async def test_a_forecast_can_be_read_as_it_stood_at_a_moment(
    session_factory: SessionFactory,
) -> None:
    hour_steps = [at(13, 15), at(13, 30), at(13, 45), at(14)]
    early, late, later = at(9, 50), at(10, 50), at(11, 50)
    rows = [
        # The same hour forecast three times, wetter each time. The rain probability
        # is on the whole-hour step only.
        forecast(
            fetched_at,
            4,
            step,
            temperature_c=temperature,
            precipitation_mm=rain,
            precipitation_probability_pct=chance if step == at(14) else None,
        )
        for fetched_at, temperature, rain, chance in (
            (early, 8.0, 0.0, 10.0),
            (late, 9.0, 0.5, 60.0),
            (later, 10.0, 1.0, 90.0),
        )
        for step in hour_steps
    ]
    # The 10:50 fetch stops halfway through the 15:00 hour; the 09:50 one covers it.
    rows += [forecast(late, 4, step) for step in (at(14, 15), at(14, 30))]
    rows += [forecast(early, 4, at(14) + QUARTER * (index + 1)) for index in range(4)]
    await save(session_factory, WeatherForecast, rows)

    found = await ask(session_factory, FORECAST_AS_ISSUED, as_of=at(11, 10))

    assert found == [
        {
            "point": 4,
            "ts": at(14),
            "fetched_at": late,
            "temperature_c": 9.0,
            "precipitation_mm": pytest.approx(2.0),
            "precipitation_probability_pct": 60.0,
        },
        {
            "point": 4,
            "ts": at(15),
            "fetched_at": early,
            "temperature_c": 10.0,
            "precipitation_mm": 0.0,
            "precipitation_probability_pct": None,
        },
    ]


async def test_each_station_gets_the_nearest_point_of_the_newest_forecast_grid(
    session_factory: SessionFactory,
) -> None:
    def station(station_id: int, latitude: float, longitude: float) -> Row:
        """A `stations` row at one place."""
        return {
            "station_id": station_id,
            "station_code": str(station_id),
            "name": str(station_id),
            "latitude": latitude,
            "longitude": longitude,
            "capacity": 20,
            "listed_at": at(0),
        }

    await save(
        session_factory,
        Station,
        [station(GODARD, 48.85, 2.35), station(NATION, 48.801, 2.35)],
    )
    await save(
        session_factory,
        WeatherForecast,
        [
            # Point 1 is 0.05 degrees south of GODARD (5.6 km); point 2 is 0.06 degrees
            # east of it, which at Paris is only 4.4 km. Point 2 is the nearer one.
            forecast(at(10, 50), 1, at(14), latitude=48.80, longitude=2.35),
            forecast(at(10, 50), 2, at(14), latitude=48.85, longitude=2.41),
            # An older fetch had a point right on GODARD. The grid is the newest fetch's.
            forecast(at(9, 50), 9, at(14), latitude=48.85, longitude=2.35),
        ],
    )

    found = await ask(session_factory, "SELECT * FROM station_weather_point ORDER BY point")

    assert found == [{"station_id": NATION, "point": 1}, {"station_id": GODARD, "point": 2}]
