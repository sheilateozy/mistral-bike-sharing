"""Timestral's input builder: what it lays out for the model, and that it never reads past `as_of`."""

import datetime
from collections.abc import Mapping

import numpy
import pytest

from tests.database.test_hourly_views import SessionFactory, day, forecast, save, station_hour
from velib.forecast.model import timestral_inputs
from velib.shared.database_tables import (
    CalendarDay,
    NetworkHour,
    Station,
    StationHour,
    StationNeighboursHour,
    WeatherForecast,
)

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)
ODEON, BASTILLE = 1001, 1002
NAN = float("nan")


def at(day_of_december: int, hour: int, minute: int = 0) -> datetime.datetime:
    """A time in December 2026, in UTC."""
    return datetime.datetime(2026, 12, day_of_december, hour, minute, tzinfo=UTC)


# The run's clock in most tests: 01:30 in Paris on Saturday 12 December.
AS_OF = at(12, 0, 30)
# History: the 29 hours that end from Thursday 20:00 to Saturday 00:00 (UTC).
FIRST_HOUR, LAST_HOUR = at(10, 20), at(12, 0)
HISTORY = tuple(FIRST_HOUR + HOUR * step for step in range(29))
TARGETS = tuple(LAST_HOUR + HOUR * step for step in range(1, 25))


def place(hour: datetime.datetime) -> int:
    """Where `hour` sits on the time axis of an array that covers history and horizon."""
    return (HISTORY + TARGETS).index(hour)


def network_hour(ts: datetime.datetime, pickups: int) -> dict[str, object]:
    """A `network_hourly` row with every station reporting."""
    return {
        "ts": ts,
        "stations": 1500,
        "flow_marks": 6000,
        "pickups": pickups,
        "returns": pickups,
        "truck_in": 0,
        "truck_out": 0,
    }


def issued(
    fetched_at: datetime.datetime,
    first_hour: datetime.datetime,
    hours: int,
    point: int = 0,
    **values: float,
) -> list[dict[str, object]]:
    """One weather forecast, as `weather_forecasts` rows: four 15-minute steps for each of `hours` hours."""
    quarter = datetime.timedelta(minutes=15)
    return [
        forecast(fetched_at, point, first_hour + HOUR * hour - quarter * step, **values)
        for hour in range(hours)
        for step in range(4)
    ]


async def seed(
    session_factory: SessionFactory,
    changed: Mapping[tuple[int, datetime.datetime], Mapping[str, object] | None] | None = None,
) -> None:
    """Fill the tables with a plain history for two stations, up to `LAST_HOUR`.

    `changed` overrides columns of one station-hour, or drops the row when it maps to None.
    One weather forecast, fetched before the history starts, covers every hour of
    history and horizon. Like the network rows, it also reaches a little before and
    after them, as the real tables do.
    """
    changed = changed or {}
    await save(
        session_factory,
        CalendarDay,
        [
            day(datetime.date(2026, 12, 10)),
            day(datetime.date(2026, 12, 11), is_school_holiday=True),
            day(datetime.date(2026, 12, 12), "saturday"),
            day(datetime.date(2026, 12, 13), "sunday_or_holiday", is_public_holiday=True),
        ],
    )
    await save(
        session_factory,
        Station,
        [
            {
                "station_id": station_id,
                "station_code": str(station_id),
                "name": name,
                "latitude": 48.85,
                "longitude": 2.35,
                "capacity": 25,
                "listed_at": FIRST_HOUR,
            }
            for station_id, name in ((ODEON, "Odéon"), (BASTILLE, "Bastille"))
        ],
    )
    rows = []
    for station_id in (ODEON, BASTILLE):
        for hour in HISTORY:
            change = changed.get((station_id, hour), {})
            if change is not None:
                rows.append(station_hour(station_id, hour, **change))
    await save(session_factory, StationHour, rows)
    network_hours = (FIRST_HOUR - HOUR, *HISTORY)
    await save(session_factory, NetworkHour, [network_hour(hour, 4000) for hour in network_hours])
    await save(session_factory, WeatherForecast, issued(at(10, 16), FIRST_HOUR - 2 * HOUR, 60))


async def build(
    session_factory: SessionFactory,
    as_of: datetime.datetime = AS_OF,
    station_ids: tuple[int, ...] = (ODEON, BASTILLE),
) -> timestral_inputs.ForecastInputs:
    """The inputs as of `as_of`, read in a session of their own."""
    async with session_factory() as session:
        return await timestral_inputs.build_inputs(session, station_ids, as_of)


async def test_history_is_every_hour_that_ended_before_the_clock_and_24_hours_follow(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)

    built = await build(session_factory)

    assert built.as_of == AS_OF
    assert built.station_ids == (ODEON, BASTILLE)
    assert built.hours == HISTORY
    assert built.target_hours == TARGETS
    assert built.pickups.shape == built.returns.shape == built.bikes.shape == (2, 29)
    assert {name: row.shape for name, row in built.known.items()} == {
        name: (2, 29 + 24)
        for group in ("calendar", "weather", "closures")
        for name in timestral_inputs.GROUP_ROWS[timestral_inputs.CovariateGroup(group)]
    }
    assert {name: row.shape for name, row in built.past.items()} == dict.fromkeys(
        timestral_inputs.GROUP_ROWS[timestral_inputs.CovariateGroup.PAST_SERIES], (2, 29)
    )


async def test_an_hour_that_ends_exactly_at_the_clock_is_history(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)

    built = await build(session_factory, as_of=LAST_HOUR)

    assert built.hours == HISTORY
    assert built.target_hours[0] == LAST_HOUR + HOUR


async def test_a_weather_forecast_fetched_exactly_at_the_clock_is_read(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    await save(session_factory, WeatherForecast, issued(AS_OF, FIRST_HOUR, 53, temperature_c=99.0))

    built = await build(session_factory)

    assert built.known["temperature_c"][0, place(TARGETS[-1])] == 99.0


async def test_demand_is_the_model_view_scaled_hours_and_a_hidden_or_missing_hour_is_nan(
    session_factory: SessionFactory,
) -> None:
    await seed(
        session_factory,
        {
            # Empty for 10 of 60 minutes: seen, and scaled up to the whole hour.
            (ODEON, at(11, 8)): {"pickups": 18, "readings_empty": 10},
            # Empty for 20 minutes: pick-ups are hidden, returns are not.
            (ODEON, at(11, 9)): {"pickups": 0, "returns": 7, "readings_empty": 20},
            # Shut all hour: both are hidden. No row at all: nothing is known.
            (BASTILLE, at(11, 10)): {"marks_out_of_service": 4},
            (BASTILLE, at(11, 11)): None,
        },
    )

    built = await build(session_factory)

    odeon, bastille = 0, 1
    assert built.pickups[odeon, place(at(11, 7))] == 18.0
    assert built.pickups[odeon, place(at(11, 8))] == pytest.approx(18 * 60 / 50)
    assert numpy.isnan(built.pickups[odeon, place(at(11, 9))])
    assert built.returns[odeon, place(at(11, 9))] == 7.0
    assert numpy.isnan(built.pickups[bastille, place(at(11, 10))])
    assert numpy.isnan(built.returns[bastille, place(at(11, 10))])
    for series in (built.pickups, built.returns, built.bikes):
        assert numpy.isnan(series[bastille, place(at(11, 11))])
    # Every other hour is known: a gap is never spread, and never turned into a zero.
    assert numpy.isnan(built.pickups).sum() == 3
    assert numpy.isnan(built.returns).sum() == 2
    assert numpy.isnan(built.bikes).sum() == 1
    assert built.pickups[bastille, place(at(11, 12))] == 18.0


async def test_bikes_and_the_past_rows_come_from_their_own_hour(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory, {(ODEON, at(11, 8)): {"bikes": 3}})
    await save(session_factory, NetworkHour, [network_hour(at(11, 8), 5120)])
    await save(
        session_factory,
        StationNeighboursHour,
        [
            {
                "station_id": ODEON,
                "ts": at(11, 8),
                "neighbours": 2,
                "readings_got": 120,
                "readings_empty": 45,
                "readings_full": 30,
                "neighbours_out_of_service": 0,
            }
        ],
    )

    built = await build(session_factory)

    odeon, bastille = 0, 1
    assert built.bikes[odeon, place(at(11, 8))] == 3.0
    assert built.bikes[odeon, place(at(11, 7))] == 5.0
    assert built.past["network_pickups"][:, place(at(11, 8))].tolist() == [5120.0, 5120.0]
    assert built.past["network_pickups"][:, place(at(11, 7))].tolist() == [4000.0, 4000.0]
    assert built.past["neighbour_minutes_empty"][odeon, place(at(11, 8))] == 45.0
    assert built.past["neighbour_minutes_full"][odeon, place(at(11, 8))] == 30.0
    # A station with no neighbour within 300 metres: nobody next door was empty or full.
    assert built.past["neighbour_minutes_empty"][bastille].tolist() == [0.0] * 29
    assert built.past["neighbour_minutes_full"][bastille].tolist() == [0.0] * 29


async def test_calendar_rows_are_zero_or_one_and_cover_the_hours_to_forecast(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)

    built = await build(session_factory)

    # An hour belongs to the Paris day it starts in. Paris is UTC+1, so Saturday's first
    # hour ends at 00:00 UTC, and Sunday's first hour is the last one forecast.
    weekend = [0.0] * 28 + [1.0] * 25
    school_holiday = [0.0] * 4 + [1.0] * 24 + [0.0] * 25
    public_holiday = [0.0] * 52 + [1.0]
    for station in (0, 1):
        assert built.known["is_weekend"][station].tolist() == weekend
        assert built.known["is_school_holiday"][station].tolist() == school_holiday
        assert built.known["is_public_holiday"][station].tolist() == public_holiday


async def test_weather_is_the_newest_forecast_issued_before_each_hour_started(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)  # one forecast from Thursday 16:00: 10 degrees, dry, wind 10
    midday = issued(
        at(11, 12, 30), at(11, 13), 36, temperature_c=8.0, precipitation_mm=0.5, wind_speed_kmh=30.0
    )
    midnight = issued(at(12, 0), at(12, 1), 24, temperature_c=11.0)
    await save(session_factory, WeatherForecast, midday + midnight)

    built = await build(session_factory)

    temperature = built.known["temperature_c"][0]
    # Issued at 12:30, so too late for the hour that started at 12:00 ...
    assert temperature[place(at(11, 13))] == 10.0
    # ... and the newest for every later hour, until the midnight forecast.
    assert temperature[place(at(11, 14)) : place(at(12, 0)) + 1].tolist() == [8.0] * 11
    assert built.known["precipitation_mm"][0, place(at(11, 14))] == pytest.approx(2.0)
    assert built.known["wind_speed_kmh"][0, place(at(11, 14))] == 30.0
    assert temperature[: place(at(11, 13))].tolist() == [10.0] * 17
    # The hours to forecast all read the newest forecast issued before the clock.
    assert temperature[place(at(12, 1)) :].tolist() == [11.0] * 24
    assert built.known["temperature_c"][1].tolist() == temperature.tolist()


async def test_weather_is_read_at_the_stations_own_grid_point_and_skips_part_hours(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    # A second grid point, far to the north: Bastille moves next to it, Odéon stays.
    await save(
        session_factory,
        Station,
        [
            {
                "station_id": BASTILLE,
                "station_code": "1002",
                "name": "Bastille",
                "latitude": 48.95,
                "longitude": 2.35,
                "capacity": 25,
                "listed_at": FIRST_HOUR,
            }
        ],
    )
    # The grid is read from the newest fetch, so that fetch carries both points. For Odéon's
    # point it holds only three of one hour's four steps: too few to count for that hour.
    north = [
        row
        for fetched_at in (at(10, 16), at(11, 6))
        for row in issued(fetched_at, FIRST_HOUR, 53, point=1, latitude=48.95, temperature_c=3.0)
    ]
    part = issued(at(11, 6), at(11, 9), 1, temperature_c=20.0)[:3]
    # A third point, far to the south, that neither station reads.
    south = issued(at(11, 6), FIRST_HOUR, 53, point=2, latitude=48.70, temperature_c=30.0)
    await save(session_factory, WeatherForecast, north + part + south)

    built = await build(session_factory)

    assert built.known["temperature_c"][0].tolist() == [10.0] * 53
    assert built.known["temperature_c"][1].tolist() == [3.0] * 53


async def test_an_hour_no_forecast_covers_has_no_weather(session_factory: SessionFactory) -> None:
    await seed(session_factory)

    # A clock half a day on: the one forecast stops at Sunday 05:00, the horizon goes on.
    built = await build(session_factory, as_of=at(12, 12, 30))

    temperature = built.known["temperature_c"][0]
    assert temperature[:58].tolist() == [10.0] * 58
    assert numpy.isnan(temperature[58:]).all()
    assert len(temperature) == 29 + 12 + 24


async def test_the_closure_state_at_the_clock_is_carried_through_the_horizon(
    session_factory: SessionFactory,
) -> None:
    await seed(
        session_factory,
        {
            (ODEON, at(11, 5)): {"marks_out_of_service": 1},  # one check of four: not shut
            (ODEON, at(11, 6)): {"marks_out_of_service": 2},  # half the hour: shut
            (ODEON, at(11, 23)): {"marks_out_of_service": 4},
            (ODEON, LAST_HOUR): {"marks_out_of_service": 4},
        },
    )
    await save(
        session_factory,
        StationNeighboursHour,
        [
            {
                "station_id": BASTILLE,
                "ts": hour,
                "neighbours": 3,
                "readings_got": 180,
                "readings_empty": 0,
                "readings_full": 0,
                "neighbours_out_of_service": shut,
            }
            for hour, shut in ((at(11, 22), 1), (LAST_HOUR, 2))
        ],
    )

    built = await build(session_factory)

    odeon, bastille = 0, 1
    shut = built.known["station_shut"]
    assert shut[odeon, place(at(11, 5))] == 0.0
    assert shut[odeon, place(at(11, 6))] == 1.0
    assert shut[odeon, place(at(11, 22))] == 0.0
    assert shut[odeon, place(at(11, 23)) :].tolist() == [1.0] * 26
    assert shut[bastille].tolist() == [0.0] * 53
    neighbours = built.known["neighbours_shut"]
    assert neighbours[bastille, place(at(11, 22))] == 1.0
    assert neighbours[bastille, place(at(11, 23))] == 0.0
    assert neighbours[bastille, place(LAST_HOUR) :].tolist() == [2.0] * 25
    assert neighbours[odeon].tolist() == [0.0] * 53


async def test_a_station_silent_at_the_clock_has_an_unknown_closure_state_ahead(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory, {(ODEON, LAST_HOUR): None})

    built = await build(session_factory)

    assert numpy.isnan(built.known["station_shut"][0, place(LAST_HOUR) :]).all()
    assert numpy.isnan(built.known["neighbours_shut"][0, place(LAST_HOUR) :]).all()
    assert built.known["station_shut"][1].tolist() == [0.0] * 53


async def test_nothing_stamped_after_the_clock_is_read(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    before = await build(session_factory)

    # Plant the future on purpose: hours that ended after the clock, the network and the
    # neighbours in those hours, a closure, and weather forecasts fetched one
    # second after the clock and later. Each carries a value that appears nowhere else.
    await save(
        session_factory,
        StationHour,
        [
            station_hour(
                station_id, hour, pickups=999, returns=999, bikes=24, marks_out_of_service=4
            )
            for station_id in (ODEON, BASTILLE)
            for hour in TARGETS[:3]
        ],
    )
    await save(session_factory, NetworkHour, [network_hour(hour, 999_999) for hour in TARGETS[:3]])
    await save(
        session_factory,
        StationNeighboursHour,
        [
            {
                "station_id": ODEON,
                "ts": hour,
                "neighbours": 3,
                "readings_got": 180,
                "readings_empty": 99,
                "readings_full": 99,
                "neighbours_out_of_service": 3,
            }
            for hour in TARGETS[:3]
        ],
    )
    for fetched_at in (AS_OF + datetime.timedelta(seconds=1), at(12, 0, 50), at(12, 6)):
        await save(
            session_factory,
            WeatherForecast,
            issued(fetched_at, FIRST_HOUR, 53, temperature_c=99.0, precipitation_mm=9.0),
        )

    after = await build(session_factory)

    assert after.hours == before.hours == HISTORY
    for name in ("pickups", "returns", "bikes"):
        numpy.testing.assert_array_equal(getattr(after, name), getattr(before, name))
    assert after.known.keys() == before.known.keys()
    assert after.past.keys() == before.past.keys()
    for name in before.known:
        numpy.testing.assert_array_equal(after.known[name], before.known[name])
    for name in before.past:
        numpy.testing.assert_array_equal(after.past[name], before.past[name])
    assert built_values(after).isdisjoint({999.0, 999_999.0, 99.0, 9.0 * 4, 24.0, 3.0})


def built_values(built: timestral_inputs.ForecastInputs) -> set[float]:
    """Every number the builder laid out, in any array."""
    arrays = [
        built.pickups,
        built.returns,
        built.bikes,
        *built.known.values(),
        *built.past.values(),
    ]
    return {float(value) for array in arrays for value in array.ravel()}


async def test_the_same_clock_later_reads_the_same_inputs_once_more_history_exists(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    live = await build(session_factory)

    # The next day's rows arrive. A replay of the old night must not see them, and a run
    # on the new night must.
    await save(session_factory, StationHour, [station_hour(ODEON, TARGETS[0], pickups=31)])
    replay = await build(session_factory)
    next_run = await build(session_factory, as_of=at(12, 1, 30))

    numpy.testing.assert_array_equal(replay.pickups, live.pickups)
    assert next_run.hours == (*HISTORY, TARGETS[0])
    assert next_run.pickups[0, -1] == 31.0
    assert numpy.isnan(next_run.pickups[1, -1])


async def test_a_clock_with_no_time_zone_is_refused(session_factory: SessionFactory) -> None:
    await seed(session_factory)

    with pytest.raises(ValueError, match="time zone"):
        await build(session_factory, as_of=AS_OF.replace(tzinfo=None))


async def test_a_station_with_no_history_before_the_clock_is_refused(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)

    with pytest.raises(ValueError, match="4242"):
        await build(session_factory, station_ids=(ODEON, 4242))


async def test_a_clock_in_another_time_zone_means_the_same_moment(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    paris = datetime.timezone(datetime.timedelta(hours=1))

    built = await build(session_factory, as_of=AS_OF.astimezone(paris))

    assert built.hours == HISTORY
    assert built.target_hours == TARGETS
