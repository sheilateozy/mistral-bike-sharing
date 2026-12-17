"""The weather history backfill: past forecast runs as issued, and the weather that happened."""

import datetime
import gzip
import json
import pathlib
from typing import Any

import httpx2
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.support.bulk import FileImporter
from velib.backfill.loading import bulk_save
from velib.backfill.tables import weather as backfill_weather
from velib.collector import fetching
from velib.collector.feeds.weather import GRID, MINUTELY_COLUMNS
from velib.shared import database
from velib.shared.database_tables import (
    BackfillLog,
    WeatherActual,
    WeatherForecast,
    WeatherModelRun,
)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)
QUARTER = datetime.timedelta(minutes=15)
RUN_03 = datetime.datetime(2026, 11, 10, 3, 0, tzinfo=UTC)
RUN_06 = datetime.datetime(2026, 11, 10, 6, 0, tzinfo=UTC)
RUN_09 = datetime.datetime(2026, 11, 10, 9, 0, tzinfo=UTC)
LATER = datetime.datetime(2026, 12, 12, 10, 50, tzinfo=UTC)  # after every test run
STEPS = 216  # 54 hours of 15-minute steps, what one run is asked for


def epoch(moment: datetime.datetime) -> int:
    """`moment` as whole epoch seconds, the way the API writes times."""
    return int(moment.timestamp())


def series_body(start: datetime.datetime, steps: int, *, shift: float = 0.0) -> bytes:
    """An Open-Meteo answer for the nine points: `steps` 15-minute steps from `start`.

    Temperature is `point + step / 10 + shift`; cloud cover, hourly, is `point + hour`.
    Rain probability is null everywhere, as the real past-run answers have it.
    """
    hours = steps // 4
    locations = []
    for point, (latitude, longitude) in enumerate(GRID):
        minutely: dict[str, list[Any]] = {
            variable: [0.0] * steps for variable in MINUTELY_COLUMNS.values()
        }
        minutely["temperature_2m"] = [point + step / 10 + shift for step in range(steps)]
        minutely["weather_code"] = [3] * steps
        minutely["is_day"] = [1] * steps
        minutely["time"] = [epoch(start + QUARTER * step) for step in range(steps)]
        locations.append(
            {
                "latitude": latitude,
                "longitude": longitude,
                "minutely_15": minutely,
                "hourly": {
                    "time": [epoch(start + HOUR * hour) for hour in range(hours)],
                    "precipitation_probability": [None] * hours,
                    "cloud_cover": [point + hour for hour in range(hours)],
                },
            }
        )
    return json.dumps(locations).encode()


class FakePastWeather:
    """Open-Meteo's two archive APIs: answers each asked run or date range, and keeps the requests.

    A run in `missing` answers 400, as the real API does for a run it didn't keep.
    """

    def __init__(self, missing: frozenset[datetime.datetime] = frozenset()) -> None:
        self.missing = missing
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Answer a Single Runs request by its `run`, a Historical Forecast one by its dates."""
        self.requests.append(request)
        params = request.url.params
        if request.url.host == "single-runs-api.open-meteo.com":
            run = datetime.datetime.fromisoformat(params["run"]).replace(tzinfo=UTC)
            if run in self.missing:
                return httpx2.Response(400, json={"error": True, "reason": "run not available"})
            return httpx2.Response(
                200, content=series_body(run, int(params["forecast_minutely_15"]))
            )
        start = datetime.datetime.fromisoformat(params["start_date"]).replace(tzinfo=UTC)
        end = datetime.datetime.fromisoformat(params["end_date"]).replace(tzinfo=UTC)
        return httpx2.Response(
            200, content=series_body(start, ((end - start).days + 1) * 96, shift=100.0)
        )

    def client(self) -> httpx2.AsyncClient:
        """The collector's own HTTP client, wired to this fake instead of the network."""
        return fetching.make_http_client(transport=httpx2.MockTransport(self))


async def fetch_runs(
    fake: FakePastWeather,
    folder: pathlib.Path,
    first: datetime.datetime = RUN_03,
    last: datetime.datetime = RUN_09,
) -> int:
    """Download the runs from `first` to `last` from the fake, with no pause between requests."""
    async with fake.client() as client:
        return await backfill_weather.fetch_runs(
            first, last, client=client, folder=folder, pause_seconds=0.0
        )


async def forecasts(session_factory: SessionFactory) -> list[WeatherForecast]:
    """Every forecast row, in key order."""
    async with session_factory() as session:
        found = await session.scalars(
            sqlalchemy.select(WeatherForecast).order_by(
                WeatherForecast.fetched_at, WeatherForecast.point, WeatherForecast.target_time
            )
        )
        return list(found.all())


async def test_each_run_three_hours_apart_is_asked_for_once_and_saved_as_it_arrived(
    tmp_path: pathlib.Path,
) -> None:
    fake = FakePastWeather()

    assert await fetch_runs(fake, tmp_path) == 3
    assert await fetch_runs(fake, tmp_path) == 0

    assert [request.url.params["run"] for request in fake.requests] == [
        "2026-11-10T03:00",
        "2026-11-10T06:00",
        "2026-11-10T09:00",
    ]
    params = fake.requests[0].url.params
    assert params["models"] == "meteofrance_seamless"
    assert params["minutely_15"].split(",") == list(MINUTELY_COLUMNS.values())
    assert params["hourly"] == "precipitation_probability,cloud_cover"
    assert params["latitude"] == "48.76,48.76,48.76,48.85,48.85,48.85,48.94,48.94,48.94"
    assert params["longitude"] == "2.20,2.35,2.50,2.20,2.35,2.50,2.20,2.35,2.50"
    assert (params["timezone"], params["timeformat"]) == ("UTC", "unixtime")
    saved = backfill_weather.run_file(tmp_path, RUN_06)
    assert gzip.decompress(saved.read_bytes()) == series_body(RUN_06, STEPS)


async def test_a_run_the_archive_did_not_keep_is_skipped_and_the_rest_still_fetched(
    tmp_path: pathlib.Path,
) -> None:
    fake = FakePastWeather(missing=frozenset({RUN_06}))

    assert await fetch_runs(fake, tmp_path) == 2

    assert not backfill_weather.run_file(tmp_path, RUN_06).exists()
    assert backfill_weather.run_file(tmp_path, RUN_09).exists()


async def test_a_run_becomes_the_forecast_that_was_known_six_hours_after_it_started(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await fetch_runs(FakePastWeather(), tmp_path, RUN_03, RUN_03)

    added = await backfill_weather.load_runs(
        RUN_03, RUN_03, folder=tmp_path, session_factory=session_factory, before=LATER
    )

    rows = await forecasts(session_factory)
    known_at = RUN_03 + 6 * HOUR
    # The same shape as a live fetch: from 2 hours before it to 48 hours after, 200 steps a point.
    assert added == len(rows) == 200 * 9
    assert {row.fetched_at for row in rows} == {known_at}
    assert min(row.target_time for row in rows) == known_at - 2 * HOUR
    assert max(row.target_time for row in rows) == known_at + 48 * HOUR - QUARTER
    row = next(row for row in rows if row.point == 4 and row.target_time == known_at)
    # 09:00 is step 24 of the 03:00 run, and its 6th hour.
    assert (row.temperature_c, row.cloud_cover_pct) == (4 + 2.4, 4 + 6)
    assert (row.latitude, row.longitude) == (48.85, 2.35)
    assert (row.weather_code, row.is_day) == (3, True)
    assert all(row.precipitation_probability_pct is None for row in rows)
    quarter_past = next(
        row for row in rows if row.point == 4 and row.target_time == known_at + QUARTER
    )
    assert quarter_past.cloud_cover_pct is None


async def test_the_model_runs_table_names_the_runs_behind_each_backfilled_forecast(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await fetch_runs(FakePastWeather(), tmp_path, RUN_03, RUN_06)

    await backfill_weather.load_runs(
        RUN_03, RUN_06, folder=tmp_path, session_factory=session_factory, before=LATER
    )

    async with session_factory() as session:
        found = (await session.scalars(sqlalchemy.select(WeatherModelRun))).all()
    runs = {
        (row.fetched_at, row.model): (row.run_started_at, row.run_published_at) for row in found
    }
    # The fine models start a run every 3 hours; ARPEGE only at 00, 06, 12 and 18. The
    # publish time of a past run isn't recorded anywhere, so it is the assumed "known at" time.
    assert runs == {
        (RUN_03 + 6 * HOUR, "meteofrance_arome_france_hd_15min"): (RUN_03, RUN_03 + 6 * HOUR),
        (RUN_03 + 6 * HOUR, "meteofrance_arome_france_hd"): (RUN_03, RUN_03 + 6 * HOUR),
        (RUN_06 + 6 * HOUR, "meteofrance_arome_france_hd_15min"): (RUN_06, RUN_06 + 6 * HOUR),
        (RUN_06 + 6 * HOUR, "meteofrance_arome_france_hd"): (RUN_06, RUN_06 + 6 * HOUR),
        (RUN_06 + 6 * HOUR, "meteofrance_arpege_europe"): (RUN_06, RUN_06 + 6 * HOUR),
    }


async def test_loading_runs_twice_adds_nothing_and_never_changes_a_row_already_there(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    known_at = RUN_03 + 6 * HOUR
    live: dict[str, Any] = {
        "fetched_at": known_at,
        "point": 0,
        "target_time": known_at,
        "latitude": 48.76,
        "longitude": 2.2,
        "temperature_c": -40.0,
        "apparent_temperature_c": None,
        "precipitation_mm": None,
        "rain_mm": None,
        "snowfall_cm": None,
        "wind_speed_kmh": None,
        "wind_gusts_kmh": None,
        "relative_humidity_pct": None,
        "precipitation_probability_pct": 55.0,
        "cloud_cover_pct": None,
        "weather_code": None,
        "is_day": None,
    }
    async with session_factory() as session, session.begin():
        await database.upsert(session, WeatherForecast, [live])
    await fetch_runs(FakePastWeather(), tmp_path, RUN_03, RUN_03)

    first = await backfill_weather.load_runs(
        RUN_03, RUN_03, folder=tmp_path, session_factory=session_factory, before=LATER
    )
    second = await backfill_weather.load_runs(
        RUN_03, RUN_03, folder=tmp_path, session_factory=session_factory, before=LATER
    )
    third = await backfill_weather.load_runs(
        RUN_03, RUN_03, folder=tmp_path, session_factory=session_factory, before=LATER, again=True
    )

    assert (first, second, third) == (200 * 9 - 1, 0, 0)
    kept = next(
        row
        for row in await forecasts(session_factory)
        if row.point == 0 and row.target_time == known_at
    )
    assert (kept.temperature_c, kept.precipitation_probability_pct) == (-40.0, 55.0)
    async with session_factory() as session:
        logged = (
            await session.scalars(
                sqlalchemy.select(BackfillLog)
                .where(BackfillLog.dataset == "weather_forecasts")
                .order_by(BackfillLog.id)
            )
        ).all()
    assert [(row.batch, row.rows_built, row.rows_inserted) for row in logged] == [
        ("2026-11-10T03:00Z", 1800, 1799),
        ("2026-11-10T03:00Z", 1800, 0),
    ]
    assert (logged[0].first_time, logged[0].last_time) == (known_at, known_at)


async def test_a_run_with_no_saved_file_is_skipped_when_loading(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await fetch_runs(FakePastWeather(missing=frozenset({RUN_06})), tmp_path)

    await backfill_weather.load_runs(
        RUN_03, RUN_09, folder=tmp_path, session_factory=session_factory, before=LATER
    )

    assert {row.fetched_at for row in await forecasts(session_factory)} == {
        RUN_03 + 6 * HOUR,
        RUN_09 + 6 * HOUR,
    }


async def test_the_weather_that_happened_goes_to_its_own_table_not_the_forecasts(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    fake = FakePastWeather()
    days = (datetime.date(2026, 11, 10), datetime.date(2026, 11, 11))

    async with fake.client() as client:
        added = await backfill_weather.backfill_actuals(
            *days, client=client, folder=tmp_path, session_factory=session_factory
        )
        again = await backfill_weather.backfill_actuals(
            *days, client=client, folder=tmp_path, session_factory=session_factory
        )

    (request,) = fake.requests  # the second call reads the saved file
    assert request.url.host == "historical-forecast-api.open-meteo.com"
    assert (request.url.params["start_date"], request.url.params["end_date"]) == (
        "2026-11-10",
        "2026-11-11",
    )
    assert request.url.params["models"] == "meteofrance_seamless"
    async with session_factory() as session:
        actuals = (await session.scalars(sqlalchemy.select(WeatherActual))).all()
    assert (added, again, len(actuals)) == (2 * 96 * 9, 0, 2 * 96 * 9)
    noon = next(
        row
        for row in actuals
        if row.point == 8 and row.target_time == datetime.datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    )
    assert (noon.temperature_c, noon.cloud_cover_pct) == (8 + 4.8 + 100.0, 8 + 12)
    assert (noon.latitude, noon.longitude) == (48.94, 2.5)
    assert await forecasts(session_factory) == []


async def test_a_run_known_only_after_the_collector_started_is_not_loaded(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await fetch_runs(FakePastWeather(), tmp_path)

    # The collector's first weather fetch was at 12:50: the 03:00 run (known at 09:00) is
    # history, the 06:00 run (known at 12:00) too, the 09:00 run (known at 15:00) is not.
    await backfill_weather.load_runs(
        RUN_03,
        RUN_09,
        folder=tmp_path,
        session_factory=session_factory,
        before=datetime.datetime(2026, 11, 10, 12, 50, tzinfo=UTC),
    )

    assert {row.fetched_at for row in await forecasts(session_factory)} == {
        RUN_03 + 6 * HOUR,
        RUN_06 + 6 * HOUR,
    }


async def test_the_weather_that_happened_is_refused_for_a_day_that_may_not_be_final(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    fake = FakePastWeather()
    today = datetime.datetime.now(UTC).date()
    too_new = today - datetime.timedelta(days=2)
    settled = today - datetime.timedelta(days=3)

    async with fake.client() as client:
        with pytest.raises(ValueError, match="two full days"):
            await backfill_weather.backfill_actuals(
                too_new, too_new, client=client, folder=tmp_path, session_factory=session_factory
            )
        assert fake.requests == []
        added = await backfill_weather.backfill_actuals(
            settled, settled, client=client, folder=tmp_path, session_factory=session_factory
        )

    assert added == 96 * 9


async def test_a_saved_answer_that_is_not_a_forecast_is_skipped_not_fatal(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    file = tmp_path / "actuals" / "2026-11-10_2026-11-10.json.gz"
    file.parent.mkdir(parents=True)
    file.write_bytes(gzip.compress(b'{"error": true}'))
    day = datetime.date(2026, 11, 10)

    async with FakePastWeather().client() as client:
        added = await backfill_weather.backfill_actuals(
            day, day, client=client, folder=tmp_path, session_factory=session_factory
        )

    assert added == 0


async def test_runs_sent_as_one_file_load_the_same_rows_as_runs_sent_as_inserts(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await fetch_runs(FakePastWeather(), tmp_path, RUN_03, RUN_09)
    await backfill_weather.load_runs(
        RUN_03, RUN_09, folder=tmp_path, session_factory=session_factory, before=LATER
    )
    as_inserts = [
        {column.name: getattr(row, column.name) for column in WeatherForecast.__table__.columns}
        for row in await forecasts(session_factory)
    ]
    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.delete(WeatherForecast))
        await session.execute(sqlalchemy.delete(BackfillLog))
    importer = FileImporter(session_factory)

    added = await backfill_weather.load_runs(
        RUN_03,
        RUN_09,
        folder=tmp_path,
        session_factory=session_factory,
        before=LATER,
        bulk=bulk_save.Bulk(importer, tmp_path / "stage", session_factory),
        runs_per_batch=2,
    )

    assert added == len(as_inserts) == 3 * 200 * 9
    assert [
        {column.name: getattr(row, column.name) for column in WeatherForecast.__table__.columns}
        for row in await forecasts(session_factory)
    ] == as_inserts
    # Three runs, two to a file: one import of two runs and one of one.
    assert importer.files == [
        ("backfill_stage_weather_forecasts", 3600),
        ("backfill_stage_weather_forecasts", 1800),
    ]
    async with session_factory() as session:
        logged = (await session.scalars(sqlalchemy.select(BackfillLog))).all()
    assert sorted((row.batch, row.rows_inserted) for row in logged) == [
        ("2026-11-10T03:00Z", 1800),
        ("2026-11-10T06:00Z", 1800),
        ("2026-11-10T09:00Z", 1800),
    ]
