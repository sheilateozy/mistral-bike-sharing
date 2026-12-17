"""The weather job: five Open-Meteo answers saved raw, then forecast and model-run rows."""

import datetime
import gzip
import json
from collections.abc import Callable
from typing import Any

import google.api_core.exceptions
import google.auth.exceptions
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.support.fakes import FakeClock, MemoryObjectStore
from tests.support.open_meteo_fake import (
    BEAT,
    HOUR_TIMES,
    NULL_POINT,
    NULL_STEP,
    RUN_TIMES,
    STEP_TIMES,
    FakeOpenMeteo,
    all_bodies,
    best_match_body,
    meta_body,
    seamless_body,
)
from velib.collector import fetching
from velib.collector.feeds import weather
from velib.shared.database_tables import FetchLog, WeatherForecast, WeatherModelRun

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

UTC = datetime.UTC
PARTS = (
    "forecast_meteofrance_seamless",
    "forecast_best_match",
    "meta_meteofrance_arome_france_hd_15min",
    "meta_meteofrance_arome_france_hd",
    "meta_meteofrance_arpege_europe",
)
FOLDER = "weather/2026/12/12/20261212T1350Z/"
POINTS = 9


async def run_fetch(
    fake: FakeOpenMeteo,
    store: MemoryObjectStore,
    session_factory: SessionFactory,
    *,
    beat: datetime.datetime = BEAT,
    collector: str = "collector-a",
) -> None:
    """Run one weather fetch for `beat` against the fake, 3 seconds after the beat."""
    run_log = fetching.RunLog(
        session_factory, collector, FakeClock(beat + datetime.timedelta(seconds=3))
    )
    async with fake.client() as client:
        await weather.fetch_weather(
            beat, client=client, store=store, run_log=run_log, session_factory=session_factory
        )


async def forecast_rows(session_factory: SessionFactory) -> list[WeatherForecast]:
    """Every `weather_forecasts` row, in key order."""
    async with session_factory() as session:
        query = sqlalchemy.select(WeatherForecast).order_by(
            WeatherForecast.fetched_at, WeatherForecast.point, WeatherForecast.target_time
        )
        return list((await session.scalars(query)).all())


async def model_run_rows(session_factory: SessionFactory) -> list[WeatherModelRun]:
    """Every `weather_model_runs` row, by model name."""
    async with session_factory() as session:
        query = sqlalchemy.select(WeatherModelRun).order_by(WeatherModelRun.model)
        return list((await session.scalars(query)).all())


async def fetch_log_rows(session_factory: SessionFactory) -> list[FetchLog]:
    """Every `fetch_log` row."""
    async with session_factory() as session:
        return list((await session.scalars(sqlalchemy.select(FetchLog))).all())


def row_at(
    rows: list[WeatherForecast], point: int, target_time: datetime.datetime
) -> WeatherForecast:
    """The one row for this point and target time (fails if there isn't exactly one)."""
    [row] = [r for r in rows if r.point == point and r.target_time == target_time]
    return row


def utc(epoch: int) -> datetime.datetime:
    """An epoch-seconds time as a UTC datetime."""
    return datetime.datetime.fromtimestamp(epoch, UTC)


async def test_the_five_requests_ask_for_all_nine_points_in_utc_unixtime(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    fake = FakeOpenMeteo(all_bodies())

    await run_fetch(fake, store, session_factory)

    by_part = {FakeOpenMeteo.part(request): request for request in fake.requests}
    assert sorted(by_part) == sorted(PARTS)
    assert len(fake.requests) == 5
    for part in ("forecast_meteofrance_seamless", "forecast_best_match"):
        request = by_part[part]
        assert str(request.url.copy_with(query=None)) == "https://api.open-meteo.com/v1/forecast"
        params = request.url.params
        assert params["latitude"] == "48.76,48.76,48.76,48.85,48.85,48.85,48.94,48.94,48.94"
        assert params["longitude"] == "2.20,2.35,2.50,2.20,2.35,2.50,2.20,2.35,2.50"
        assert (params["timezone"], params["timeformat"]) == ("UTC", "unixtime")
    seamless = by_part["forecast_meteofrance_seamless"].url.params
    assert seamless["models"] == "meteofrance_seamless"
    assert seamless["minutely_15"] == (
        "temperature_2m,apparent_temperature,precipitation,rain,snowfall,weather_code,"
        "wind_speed_10m,wind_gusts_10m,relative_humidity_2m,is_day"
    )
    # Seven days back, for the weather that happened, and two days ahead.
    assert (seamless["past_minutely_15"], seamless["forecast_minutely_15"]) == ("672", "192")
    assert seamless["hourly"] == "cloud_cover"
    assert (seamless["past_hours"], seamless["forecast_hours"]) == ("168", "1")
    best = by_part["forecast_best_match"].url.params
    assert best["models"] == "best_match"
    assert best["hourly"] == "precipitation_probability,cloud_cover"
    assert (best["past_hours"], best["forecast_hours"]) == ("2", "48")
    meta = by_part["meta_meteofrance_arpege_europe"]
    assert str(meta.url) == (
        "https://api.open-meteo.com/data/meteofrance_arpege_europe/static/meta.json"
    )


async def test_a_full_fetch_saves_five_raw_files_and_records_success(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    bodies = all_bodies()

    with structlog.testing.capture_logs() as logs:
        await run_fetch(FakeOpenMeteo(bodies), store, session_factory)

    assert sorted(store.objects) == sorted(f"{FOLDER}{part}.json.gz" for part in PARTS)
    for part in PARTS:
        assert gzip.decompress(store.objects[f"{FOLDER}{part}.json.gz"]) == bodies[part]
    [row] = await fetch_log_rows(session_factory)
    assert (row.feed, row.scheduled_at, row.ok, row.saved, row.error) == (
        "weather",
        BEAT,
        True,
        True,
        None,
    )
    assert row.data_timestamp == utc(RUN_TIMES["meteofrance_arome_france_hd_15min"][1])
    [succeeded] = [line for line in logs if line["event"] == "fetch_succeeded"]
    assert succeeded["feed"] == "weather"
    assert [line["event"] for line in logs].count("weather_rows_built") == 1


async def test_a_full_fetch_builds_one_row_per_point_and_step(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    rows = await forecast_rows(session_factory)
    assert len(rows) == POINTS * len(STEP_TIMES)
    fourteen = datetime.datetime(2026, 12, 12, 14, 0, tzinfo=UTC)
    row = row_at(rows, 4, fourteen)
    assert row.fetched_at == BEAT
    assert row.target_time == fourteen
    assert row.target_time.utcoffset() == datetime.timedelta(0)
    # The requested point, not the grid cell the API echoed back.
    assert (row.latitude, row.longitude) == (48.85, 2.35)
    assert (row.temperature_c, row.apparent_temperature_c) == (18.0, 15.0)
    assert (row.precipitation_mm, row.rain_mm, row.snowfall_cm) == (2.0, 1.0, 0.0)
    assert (row.weather_code, row.wind_speed_kmh, row.wind_gusts_kmh) == (3, 16.5, 34.0)
    assert row.relative_humidity_pct == 84.0
    assert row.is_day is True
    assert (row.precipitation_probability_pct, row.cloud_cover_pct) == (14.0, 55.0)
    assert row_at(rows, 0, STEP_TIMES[0]).is_day is False


async def test_null_in_the_answer_stays_null_in_the_row(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    rows = await forecast_rows(session_factory)
    row = row_at(rows, NULL_POINT, STEP_TIMES[NULL_STEP])
    assert (row.temperature_c, row.apparent_temperature_c, row.weather_code) == (None, None, None)
    assert row.wind_speed_kmh == 20.5


async def test_rain_probability_sits_only_on_the_hour_rows_of_the_same_point(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    rows = await forecast_rows(session_factory)
    on_the_hour = [row for row in rows if row.target_time in HOUR_TIMES]
    assert len(on_the_hour) == POINTS * 2  # 13:00 and 14:00; 15:00 has no 15-minute step
    assert all(row.precipitation_probability_pct is not None for row in on_the_hour)
    others = [row for row in rows if row.target_time not in HOUR_TIMES]
    assert all(
        (row.precipitation_probability_pct, row.cloud_cover_pct) == (None, None) for row in others
    )
    thirteen = row_at(rows, 7, HOUR_TIMES[0])
    assert (thirteen.precipitation_probability_pct, thirteen.cloud_cover_pct) == (7.0, 57.0)


async def test_a_full_fetch_records_which_model_runs_the_forecast_came_from(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    runs = await model_run_rows(session_factory)
    assert [(run.fetched_at, run.model) for run in runs] == [
        (BEAT, "meteofrance_arome_france_hd"),
        (BEAT, "meteofrance_arome_france_hd_15min"),
        (BEAT, "meteofrance_arpege_europe"),
    ]
    for run in runs:
        started, published = RUN_TIMES[run.model]
        assert (run.run_started_at, run.run_published_at) == (utc(started), utc(published))


async def test_a_later_forecast_never_overwrites_an_earlier_one(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    later = BEAT + datetime.timedelta(hours=1)

    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)
    await run_fetch(FakeOpenMeteo(all_bodies(shift=5.0)), store, session_factory, beat=later)

    rows = await forecast_rows(session_factory)
    assert len(rows) == 2 * POINTS * len(STEP_TIMES)
    same_target = [
        (row.fetched_at, row.temperature_c)
        for row in rows
        if row.point == 0 and row.target_time == STEP_TIMES[4]
    ]
    assert same_target == [(BEAT, 14.0), (later, 19.0)]


async def test_the_second_copy_keeps_the_first_files_and_records_saved_false(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    first_bodies = all_bodies()
    await run_fetch(FakeOpenMeteo(first_bodies), store, session_factory)
    first_files = dict(store.objects)

    await run_fetch(
        FakeOpenMeteo(all_bodies(shift=5.0)), store, session_factory, collector="collector-b"
    )

    assert store.objects == first_files
    second = [
        row for row in await fetch_log_rows(session_factory) if row.collector == "collector-b"
    ]
    [row] = second
    assert (row.ok, row.saved) == (True, False)
    rows = await forecast_rows(session_factory)
    assert len(rows) == POINTS * len(STEP_TIMES)
    assert row_at(rows, 0, STEP_TIMES[4]).temperature_c == 14.0


async def test_a_failed_best_match_request_still_saves_the_rest(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    fake = FakeOpenMeteo(all_bodies(), failing=frozenset({"forecast_best_match"}))

    with structlog.testing.capture_logs() as logs:
        await run_fetch(fake, store, session_factory)

    assert [FakeOpenMeteo.part(r) for r in fake.requests].count("forecast_best_match") == 3
    assert sorted(store.objects) == sorted(
        f"{FOLDER}{part}.json.gz" for part in PARTS if part != "forecast_best_match"
    )
    [failed] = [line for line in logs if line["event"] == "fetch_failed"]
    assert failed["feed"] == "weather"
    assert "forecast_best_match" in failed["error"]
    assert "forecast_meteofrance_seamless" not in failed["error"]
    [log_row] = await fetch_log_rows(session_factory)
    assert (log_row.ok, log_row.saved) == (False, False)
    rows = await forecast_rows(session_factory)
    assert len(rows) == POINTS * len(STEP_TIMES)
    assert all(row.precipitation_probability_pct is None for row in rows)
    assert all(row.cloud_cover_pct is None for row in rows)


async def test_a_failed_main_forecast_gives_no_forecast_rows_but_keeps_model_runs(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    fake = FakeOpenMeteo(all_bodies(), failing=frozenset({"forecast_meteofrance_seamless"}))

    await run_fetch(fake, store, session_factory)

    assert await forecast_rows(session_factory) == []
    assert len(await model_run_rows(session_factory)) == 3
    [log_row] = await fetch_log_rows(session_factory)
    assert log_row.ok is False
    assert log_row.error is not None
    assert "forecast_meteofrance_seamless" in log_row.error


async def test_an_answer_that_is_not_json_is_not_saved(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    bodies = all_bodies()
    bodies["forecast_meteofrance_seamless"] = b"<html>Bad gateway</html>"

    await run_fetch(FakeOpenMeteo(bodies), store, session_factory)

    assert f"{FOLDER}forecast_meteofrance_seamless.json.gz" not in store.objects
    assert len(store.objects) == 4
    [log_row] = await fetch_log_rows(session_factory)
    assert log_row.ok is False


async def test_a_corrupt_main_forecast_file_is_logged_and_treated_as_missing(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    bodies = all_bodies()
    corrupt_name = f"{FOLDER}forecast_meteofrance_seamless.json.gz"
    # Valid JSON, but only two of the nine locations.
    store.objects[corrupt_name] = gzip.compress(b'[{"minutely_15": {"time": []}}, {}]', mtime=0)
    meta_part = "meta_meteofrance_arpege_europe"
    store.objects[f"{FOLDER}{meta_part}.json.gz"] = gzip.compress(bodies[meta_part], mtime=0)

    with structlog.testing.capture_logs() as logs:
        written = await weather.build_weather_rows(
            BEAT, store=store, session_factory=session_factory
        )

    assert written == 0
    assert await forecast_rows(session_factory) == []
    assert [run.model for run in await model_run_rows(session_factory)] == [
        "meteofrance_arpege_europe"
    ]
    [invalid] = [line for line in logs if line["event"] == "weather_file_invalid"]
    assert (invalid["log_level"], invalid["name"]) == ("error", corrupt_name)


async def test_building_a_beat_twice_gives_the_same_rows(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    written = await weather.build_weather_rows(BEAT, store=store, session_factory=session_factory)

    assert written == POINTS * len(STEP_TIMES)
    assert len(await forecast_rows(session_factory)) == POINTS * len(STEP_TIMES)
    assert len(await model_run_rows(session_factory)) == 3


def test_weather_names_follow_the_beat_folder_layout() -> None:
    assert weather.weather_name(BEAT, "forecast_best_match") == (
        f"{FOLDER}forecast_best_match.json.gz"
    )


class StoreRefusingOneSave(MemoryObjectStore):
    """A bucket whose saves of one part fail as if Google Cloud Storage were down."""

    def __init__(self, part: str, error: Exception | None = None) -> None:
        super().__init__()
        self.part = part
        self.error = error or google.api_core.exceptions.ServiceUnavailable("bucket unavailable")

    async def create(self, name: str, data: bytes) -> bool:
        """Fail the save of `part`; save everything else normally."""
        if name.endswith(f"/{self.part}.json.gz"):
            raise self.error
        return await super().create(name, data)


class StoreFailingReads(MemoryObjectStore):
    """A bucket that saves normally but can't read anything back."""

    async def read(self, name: str) -> bytes:
        """Always fail, as if Google Cloud Storage were down."""
        raise google.api_core.exceptions.ServiceUnavailable(f"cannot read {name}")


def save_part(store: MemoryObjectStore, part: str, body: bytes) -> str:
    """Put one part's body in the store as the fetch would have saved it; returns its name."""
    name = f"{FOLDER}{part}.json.gz"
    store.objects[name] = gzip.compress(body, mtime=0)
    return name


def edited_main_body(edit: Callable[[list[dict[str, Any]]], None]) -> bytes:
    """The main forecast answer, changed in place by `edit`."""
    locations = json.loads(seamless_body())
    edit(locations)
    return json.dumps(locations).encode()


async def test_a_failed_save_of_one_part_never_stops_the_others(
    session_factory: SessionFactory,
) -> None:
    store = StoreRefusingOneSave("forecast_best_match")

    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    assert sorted(store.objects) == sorted(
        f"{FOLDER}{part}.json.gz" for part in PARTS if part != "forecast_best_match"
    )
    [log_row] = await fetch_log_rows(session_factory)
    assert log_row.ok is False
    assert log_row.error is not None
    assert "forecast_best_match: ServiceUnavailable" in log_row.error
    rows = await forecast_rows(session_factory)
    assert len(rows) == POINTS * len(STEP_TIMES)
    assert all(row.precipitation_probability_pct is None for row in rows)
    assert len(await model_run_rows(session_factory)) == 3


async def test_a_credentials_failure_on_save_is_a_recorded_failure_too(
    session_factory: SessionFactory,
) -> None:
    # Google's login library has its own error family, apart from its API errors.
    store = StoreRefusingOneSave(
        "forecast_best_match", google.auth.exceptions.RefreshError("token refresh failed")
    )

    await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    assert len(store.objects) == 4
    [log_row] = await fetch_log_rows(session_factory)
    assert log_row.ok is False
    assert log_row.error is not None
    assert "forecast_best_match: RefreshError" in log_row.error


async def test_a_main_file_with_a_short_variable_is_invalid(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    def drop_one_rain_value(locations: list[dict[str, Any]]) -> None:
        locations[3]["minutely_15"]["rain"].pop()

    name = save_part(store, "forecast_meteofrance_seamless", edited_main_body(drop_one_rain_value))
    model = "meteofrance_arpege_europe"
    save_part(store, f"meta_{model}", meta_body(model))

    with structlog.testing.capture_logs() as logs:
        written = await weather.build_weather_rows(
            BEAT, store=store, session_factory=session_factory
        )

    assert written == 0
    assert await forecast_rows(session_factory) == []
    assert [run.model for run in await model_run_rows(session_factory)] == [model]
    [invalid] = [line for line in logs if line["event"] == "weather_file_invalid"]
    assert (invalid["log_level"], invalid["name"]) == ("error", name)


async def test_a_main_file_with_a_repeated_time_is_invalid(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    def repeat_first_time(locations: list[dict[str, Any]]) -> None:
        times = locations[0]["minutely_15"]["time"]
        times[1] = times[0]

    name = save_part(store, "forecast_meteofrance_seamless", edited_main_body(repeat_first_time))
    model = "meteofrance_arpege_europe"
    save_part(store, f"meta_{model}", meta_body(model))

    with structlog.testing.capture_logs() as logs:
        written = await weather.build_weather_rows(
            BEAT, store=store, session_factory=session_factory
        )

    assert written == 0
    assert [run.model for run in await model_run_rows(session_factory)] == [model]
    [invalid] = [line for line in logs if line["event"] == "weather_file_invalid"]
    assert invalid["name"] == name


async def test_an_hourly_file_with_a_short_variable_leaves_probability_null(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    hourly = json.loads(best_match_body())
    hourly[5]["hourly"]["cloud_cover"].pop()
    save_part(store, "forecast_meteofrance_seamless", seamless_body())
    name = save_part(store, "forecast_best_match", json.dumps(hourly).encode())

    with structlog.testing.capture_logs() as logs:
        written = await weather.build_weather_rows(
            BEAT, store=store, session_factory=session_factory
        )

    assert written == POINTS * len(STEP_TIMES)
    rows = await forecast_rows(session_factory)
    assert all(
        (row.precipitation_probability_pct, row.cloud_cover_pct) == (None, None) for row in rows
    )
    [invalid] = [line for line in logs if line["event"] == "weather_file_invalid"]
    assert invalid["name"] == name


async def test_a_meta_answer_of_the_wrong_shape_is_saved_but_gives_no_run_row(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    bodies = all_bodies()
    part = "meta_meteofrance_arome_france_hd_15min"
    bodies[part] = b'{"error": true, "reason": "maintenance"}'

    with structlog.testing.capture_logs() as logs:
        await run_fetch(FakeOpenMeteo(bodies), store, session_factory)

    assert gzip.decompress(store.objects[f"{FOLDER}{part}.json.gz"]) == bodies[part]
    [log_row] = await fetch_log_rows(session_factory)
    assert (log_row.ok, log_row.saved, log_row.data_timestamp) == (True, True, None)
    [invalid] = [line for line in logs if line["event"] == "weather_file_invalid"]
    assert invalid["name"] == f"{FOLDER}{part}.json.gz"
    assert [run.model for run in await model_run_rows(session_factory)] == [
        "meteofrance_arome_france_hd",
        "meteofrance_arpege_europe",
    ]


async def test_a_run_time_no_calendar_can_hold_is_a_malformed_answer_not_a_crash(
    store: MemoryObjectStore, session_factory: SessionFactory
) -> None:
    bodies = all_bodies()
    part = "meta_meteofrance_arome_france_hd_15min"
    # Milliseconds where seconds belong: far beyond the year 9999.
    answer = json.loads(bodies[part])
    answer["last_run_availability_time"] *= 1000
    bodies[part] = json.dumps(answer).encode()

    with structlog.testing.capture_logs() as logs:
        await run_fetch(FakeOpenMeteo(bodies), store, session_factory)

    [log_row] = await fetch_log_rows(session_factory)
    assert (log_row.ok, log_row.data_timestamp) == (True, None)
    [invalid] = [line for line in logs if line["event"] == "weather_file_invalid"]
    assert invalid["name"] == f"{FOLDER}{part}.json.gz"
    assert len(await model_run_rows(session_factory)) == 2


async def test_a_bucket_read_failure_while_building_never_raises_out_of_the_job(
    session_factory: SessionFactory,
) -> None:
    store = StoreFailingReads()

    with structlog.testing.capture_logs() as logs:
        await run_fetch(FakeOpenMeteo(all_bodies()), store, session_factory)

    assert len(store.objects) == 5
    [log_row] = await fetch_log_rows(session_factory)
    assert log_row.ok is True
    [failed] = [line for line in logs if line["event"] == "weather_rows_build_failed"]
    assert (failed["log_level"], failed["beat"]) == ("error", BEAT.isoformat())
    assert await forecast_rows(session_factory) == []
    # A rebuild run on its own still fails loudly.
    with pytest.raises(google.api_core.exceptions.ServiceUnavailable):
        await weather.build_weather_rows(BEAT, store=store, session_factory=session_factory)
