"""The weather job also keeps `weather_actuals` current, from the past steps of its main answer."""

import asyncio
import datetime
import gzip
import json
from typing import Any, Self, cast

import pytest
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.fakes import MemoryObjectStore
from tests.open_meteo_fake import BEAT, STEP_TIMES, FakeOpenMeteo, all_bodies, seamless_body
from tests.test_weather import FOLDER, POINTS, forecast_rows, run_fetch, save_part
from velib import db
from velib.collector import weather
from velib.models import WeatherActual

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

UTC = datetime.UTC
STEP = datetime.timedelta(minutes=15)
MAIN = "forecast_meteofrance_seamless"
# The step the 13:50 beat falls in. The fake's steps up to it: 13:00, 13:15, 13:30, 13:45.
BEAT_STEP = datetime.datetime(2026, 12, 12, 13, 45, tzinfo=UTC)
PAST_STEPS = STEP_TIMES[:4]
ACTUAL_COLUMNS = tuple(column.name for column in sqlalchemy.inspect(WeatherActual).columns)


async def actual_rows(session_factory: SessionFactory) -> list[dict[str, Any]]:
    """Every `weather_actuals` row as a dict of its columns, in key order."""
    async with session_factory() as session:
        query = sqlalchemy.select(WeatherActual).order_by(
            WeatherActual.point, WeatherActual.target_time
        )
        return [
            {column: getattr(row, column) for column in ACTUAL_COLUMNS}
            for row in (await session.scalars(query)).all()
        ]


async def seed_actual(session_factory: SessionFactory, target_time: datetime.datetime) -> None:
    """Put one row for point 0 at `target_time` in `weather_actuals`, every value 1."""
    row: dict[str, Any] = dict.fromkeys(ACTUAL_COLUMNS, 1)
    row.update(point=0, target_time=target_time, is_day=True)
    async with session_factory() as session, session.begin():
        await db.upsert(session, WeatherActual, [row])


def main_params(fake: FakeOpenMeteo) -> dict[str, str]:
    """The query parameters of the one main-forecast request the fake received."""
    [request] = [r for r in fake.requests if FakeOpenMeteo.part(r) == MAIN]
    return dict(request.url.params)


async def test_a_fetch_saves_the_weather_that_happened_for_every_point_and_past_step(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    rows = await actual_rows(session_factory)
    assert [(row["point"], row["target_time"]) for row in rows] == [
        (point, step) for point in range(POINTS) for step in PAST_STEPS
    ]
    # Point 4 at 13:00, step 0 of the fake: every value written out by hand.
    assert rows[4 * len(PAST_STEPS)] == {
        "point": 4,
        "target_time": STEP_TIMES[0],
        "latitude": 48.85,
        "longitude": 2.35,
        "temperature_c": 14.0,
        "apparent_temperature_c": 11.0,
        "precipitation_mm": 0.0,
        "rain_mm": 0.0,
        "snowfall_cm": 0.0,
        "wind_speed_kmh": 16.5,
        "wind_gusts_kmh": 34.0,
        "relative_humidity_pct": 80.0,
        # The main answer's own hourly cloud cover (70 + ...), not the best-match one (50 + ...).
        "cloud_cover_pct": 74.0,
        "weather_code": 3,
        "is_day": False,
    }
    # Cloud cover is hourly: off the hour it stays NULL.
    assert [row["cloud_cover_pct"] for row in rows[: len(PAST_STEPS)]] == [70.0, None, None, None]


@pytest.mark.parametrize(
    ("beat", "newest_step"),
    [
        (datetime.datetime(2026, 12, 12, 13, 44, tzinfo=UTC), STEP_TIMES[2]),
        (datetime.datetime(2026, 12, 12, 13, 45, tzinfo=UTC), STEP_TIMES[3]),
        (datetime.datetime(2026, 12, 12, 13, 59, tzinfo=UTC), STEP_TIMES[3]),
        (datetime.datetime(2026, 12, 12, 14, 0, tzinfo=UTC), STEP_TIMES[4]),
    ],
)
async def test_only_steps_up_to_the_beat_count_as_weather_that_happened(
    beat: datetime.datetime,
    newest_step: datetime.datetime,
    store: MemoryObjectStore,
    session_factory: SessionFactory,
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory, beat=beat)

    rows = await actual_rows(session_factory)
    assert max(row["target_time"] for row in rows) == newest_step
    assert min(row["target_time"] for row in rows) == STEP_TIMES[0]


async def test_a_later_fetch_overwrites_the_weather_that_happened_for_the_same_step(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    later = BEAT + datetime.timedelta(hours=1)
    revised = json.loads(seamless_body())
    for name, value in (
        ("temperature_2m", -1.5),
        ("apparent_temperature", -4.0),
        ("precipitation", 7.0),
        ("rain", 6.0),
        ("snowfall", 0.7),
        ("weather_code", 71),
        ("wind_speed_10m", 40.0),
        ("wind_gusts_10m", 80.0),
        ("relative_humidity_2m", 33),
        ("is_day", 1),
    ):
        revised[0]["minutely_15"][name][0] = value
    revised[0]["hourly"]["cloud_cover"][0] = 9
    bodies = all_bodies()
    bodies[MAIN] = json.dumps(revised).encode()

    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)
    await run_fetch(FakeOpenMeteo(bodies), store, session_factory, beat=later)

    rows = await actual_rows(session_factory)
    # One row per point and step: the later fetch reaches 14:15 and adds no second copy.
    assert len(rows) == POINTS * len(STEP_TIMES)
    assert rows[0] == {
        "point": 0,
        "target_time": STEP_TIMES[0],
        "latitude": 48.76,
        "longitude": 2.2,
        "temperature_c": -1.5,
        "apparent_temperature_c": -4.0,
        "precipitation_mm": 7.0,
        "rain_mm": 6.0,
        "snowfall_cm": 0.7,
        "wind_speed_kmh": 40.0,
        "wind_gusts_kmh": 80.0,
        "relative_humidity_pct": 33.0,
        "cloud_cover_pct": 9.0,
        "weather_code": 71,
        "is_day": True,
    }


@pytest.mark.parametrize(
    ("beat", "first_forecast_step"),
    [
        # Two hours before the step the beat falls in, and nothing older.
        (datetime.datetime(2026, 12, 12, 15, 50, tzinfo=UTC), STEP_TIMES[3]),
        (datetime.datetime(2026, 12, 12, 15, 59, tzinfo=UTC), STEP_TIMES[3]),
        (datetime.datetime(2026, 12, 12, 16, 0, tzinfo=UTC), STEP_TIMES[4]),
        (datetime.datetime(2026, 12, 12, 15, 44, tzinfo=UTC), STEP_TIMES[2]),
    ],
)
async def test_older_past_steps_never_land_in_the_forecast_table(
    beat: datetime.datetime,
    first_forecast_step: datetime.datetime,
    store: MemoryObjectStore,
    session_factory: SessionFactory,
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory, beat=beat)

    forecasts = await forecast_rows(session_factory)
    assert min(row.target_time for row in forecasts) == first_forecast_step
    assert max(row.target_time for row in forecasts) == STEP_TIMES[-1]
    # The weather that happened still gets every step of the answer.
    assert len(await actual_rows(session_factory)) == POINTS * len(STEP_TIMES)


@pytest.mark.parametrize(
    ("newest_saved_step", "past_steps", "past_hours"),
    [
        # Nothing newer than two days is missing: ask for two days.
        (BEAT_STEP - STEP, "192", "48"),
        (BEAT_STEP - 192 * STEP, "192", "48"),
        # A longer hole: ask back to the newest saved step, so one fetch closes it.
        (BEAT_STEP - 193 * STEP, "193", "49"),
        (BEAT_STEP - 288 * STEP, "288", "72"),
        (BEAT_STEP - 1344 * STEP, "1344", "336"),
        # Never more than two weeks, which Open-Meteo still counts as one request.
        (BEAT_STEP - 1345 * STEP, "1344", "336"),
        (BEAT_STEP - 5000 * STEP, "1344", "336"),
    ],
)
async def test_the_request_reaches_back_to_the_newest_saved_step(
    newest_saved_step: datetime.datetime,
    past_steps: str,
    past_hours: str,
    store: MemoryObjectStore,
    session_factory: SessionFactory,
) -> None:
    await seed_actual(session_factory, newest_saved_step)
    fake = FakeOpenMeteo(all_bodies())

    await run_fetch(fake, store, session_factory)

    params = main_params(fake)
    assert (params["past_minutely_15"], params["past_hours"]) == (past_steps, past_hours)
    assert (params["forecast_minutely_15"], params["forecast_hours"]) == ("192", "1")


async def test_a_database_outage_never_stops_the_answers_from_being_saved(
    store: MemoryObjectStore,
) -> None:
    # Nothing listens on port 1, so every connection is refused at once.
    engine = db.make_engine("postgresql+psycopg://nobody@127.0.0.1:1/nothing")
    fake = FakeOpenMeteo(all_bodies())

    with structlog.testing.capture_logs() as logs, pytest.raises(sqlalchemy.exc.OperationalError):
        await run_fetch(fake, store, db.make_session_factory(engine))
    await engine.dispose()

    assert len(store.objects) == 5
    assert main_params(fake)["past_minutely_15"] == "192"
    assert "newest_actual_read_failed" in [line["event"] for line in logs]


async def test_a_database_that_hangs_is_given_up_on_and_two_days_are_asked_for(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(weather, "NEWEST_ACTUAL_READ_SECONDS", 0.2)
    await seed_actual(session_factory, BEAT_STEP - 288 * STEP)

    # Another connection holds the table, so the read can connect but never finish.
    async with engine.connect() as blocker:
        await blocker.execute(
            sqlalchemy.text("LOCK TABLE weather_actuals IN ACCESS EXCLUSIVE MODE")
        )
        with structlog.testing.capture_logs() as logs:
            past_steps = await weather._past_steps(BEAT, session_factory)
        await blocker.rollback()

    assert past_steps == 192
    assert [line["event"] for line in logs] == ["newest_actual_read_failed"]


class SessionsThatFail:
    """A session factory whose sessions never open: they raise `error`, or hang if there is none."""

    def __init__(self, error: Exception | None) -> None:
        self.error = error

    def __call__(self) -> Self:
        """Stand in for a new session."""
        return self

    async def __aenter__(self) -> Self:
        """Fail the way the database driver would while connecting."""
        if self.error is None:
            # Never set: only the caller's own time limit ends the wait.
            await asyncio.Event().wait()
            raise AssertionError("the read was never given up on")
        raise self.error

    async def __aexit__(self, *_: object) -> None:
        """Nothing to close."""


@pytest.mark.parametrize("error", [ConnectionResetError("connection reset by peer"), None])
async def test_a_connection_that_breaks_or_hangs_means_two_days_are_asked_for(
    error: Exception | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(weather, "NEWEST_ACTUAL_READ_SECONDS", 0.05)

    with structlog.testing.capture_logs() as logs:
        past_steps = await weather._past_steps(BEAT, cast(SessionFactory, SessionsThatFail(error)))

    assert past_steps == 192
    assert [line["event"] for line in logs] == ["newest_actual_read_failed"]


async def test_a_main_file_without_the_cloud_series_gives_forecasts_but_no_actuals(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await seed_actual(session_factory, STEP_TIMES[0])
    before = await actual_rows(session_factory)
    name = save_part(store, MAIN, seamless_body(cloud=False))

    with structlog.testing.capture_logs() as logs:
        written = await weather.build_weather_rows(
            BEAT, store=store, session_factory=session_factory
        )

    assert written == POINTS * len(STEP_TIMES)
    # A row with no cloud cover would wipe the cloud cover an earlier fetch saved.
    assert await actual_rows(session_factory) == before
    [invalid] = [line for line in logs if line["event"] == "weather_file_invalid"]
    assert invalid["name"] == name


async def test_a_cloud_series_that_does_not_line_up_gives_forecasts_but_no_actuals(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    locations = json.loads(seamless_body())
    del locations[3]["hourly"]["cloud_cover"][0]
    save_part(store, MAIN, json.dumps(locations).encode())

    written = await weather.build_weather_rows(BEAT, store=store, session_factory=session_factory)

    assert written == POINTS * len(STEP_TIMES)
    assert await actual_rows(session_factory) == []


async def test_a_failed_main_forecast_gives_no_actuals(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    fake = FakeOpenMeteo(all_bodies(), failing=frozenset({MAIN}))

    await run_fetch(fake, store, session_factory)

    assert await actual_rows(session_factory) == []


async def test_building_a_beat_twice_gives_the_same_actuals(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)
    first = await actual_rows(session_factory)

    with structlog.testing.capture_logs() as logs:
        await weather.build_weather_rows(BEAT, store=store, session_factory=session_factory)

    assert await actual_rows(session_factory) == first
    [built] = [line for line in logs if line["event"] == "weather_rows_built"]
    assert built["actuals"] == POINTS * len(PAST_STEPS)


async def test_the_saved_main_file_is_the_answer_exactly_as_it_arrived(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    bodies = all_bodies()

    await run_fetch(FakeOpenMeteo(bodies), store, session_factory)

    assert gzip.decompress(store.objects[f"{FOLDER}{MAIN}.json.gz"]) == bodies[MAIN]
