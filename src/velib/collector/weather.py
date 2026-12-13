"""The weather job: fetch Open-Meteo's forecasts for a grid over Paris, save them raw, build rows.

Once an hour the job makes five requests: the main 15-minute forecast
(`meteofrance_seamless`), the hourly rain probability and cloud cover
(`best_match`), and the run times of the three Météo-France models the seamless
forecast is stitched from. Each answer is saved once, gzipped, exactly as it
arrived. The rows are then built from the saved files, never from memory, so they
can be rebuilt at any time and both collector copies write the same rows.

Every forecast row keeps two times: the time it is about (`target_time`) and the
beat it was fetched on (`fetched_at`). A later fetch adds new rows and never
overwrites an earlier one, so a backtest can hand a model exactly the forecast it
would have had at that moment.

The main answer also reaches two days back. Its steps up to the beat are the
weather that happened, as best known so far, and go to `weather_actuals`: one row
per point and step, which a later fetch overwrites. Open-Meteo builds those past
steps the way its Historical Forecast API does (the first hours of each model run,
joined), which is where the table's older rows came from: on 13 Dec 2026 the two
gave the same value in every column for all of 9 to 12 Dec. Past steps older than
two hours never become forecast rows.
"""

import asyncio
import dataclasses
import datetime
import gzip
import json
import zlib
from typing import Annotated, Any, Self

import httpx2
import pydantic
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio
import structlog

from velib import db
from velib.collector import fetching
from velib.collector.stations import FeedEpoch
from velib.models import Feed, WeatherActual, WeatherForecast, WeatherModelRun
from velib.storage import STORE_ERRORS, ObjectStore

log = structlog.get_logger()

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
META_URL = "https://api.open-meteo.com/data/{model}/static/meta.json"
WEATHER_PREFIX = "weather/"

# Nine (latitude, longitude) points over Paris, row by row from the south-west corner.
# A forecast row's `point` is the index in this tuple.
GRID = tuple((lat, lon) for lat in (48.76, 48.85, 48.94) for lon in (2.20, 2.35, 2.50))
# The Météo-France models `meteofrance_seamless` stitches together, finest first.
RUN_MODELS = (
    "meteofrance_arome_france_hd_15min",
    "meteofrance_arome_france_hd",
    "meteofrance_arpege_europe",
)

MAIN_PART = "forecast_meteofrance_seamless"
PROBABILITY_PART = "forecast_best_match"
# The model whose publish time is the fetch's data timestamp: it is the one updated most often.
DATA_TIMESTAMP_PART = f"meta_{RUN_MODELS[0]}"

# Row column -> Open-Meteo's 15-minute variable. Units: °C, °C, mm, mm, cm, WMO code,
# km/h, km/h, %, and 1 for daylight.
MINUTELY_COLUMNS = {
    "temperature_c": "temperature_2m",
    "apparent_temperature_c": "apparent_temperature",
    "precipitation_mm": "precipitation",
    "rain_mm": "rain",
    "snowfall_cm": "snowfall",
    "weather_code": "weather_code",
    "wind_speed_kmh": "wind_speed_10m",
    "wind_gusts_kmh": "wind_gusts_10m",
    "relative_humidity_pct": "relative_humidity_2m",
    "is_day": "is_day",
}
_GRID_PARAMS = {
    "latitude": ",".join(f"{lat:.2f}" for lat, _ in GRID),
    "longitude": ",".join(f"{lon:.2f}" for _, lon in GRID),
    "timezone": "UTC",
    "timeformat": "unixtime",
}

STEP = datetime.timedelta(minutes=15)
_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
# Past steps that stay forecast rows: the two hours before the step the beat falls in,
# which is what every fetch asked for until 14 Dec 2026.
FORECAST_PAST_STEPS = 8
# Past steps asked for, for the weather that happened: two days, the time after which
# Open-Meteo's past values are taken as final (the history load waits as long).
ACTUALS_PAST_STEPS = 2 * 24 * 4
# The most past steps one request asks for: two weeks. Open-Meteo counts a longer span
# as more than one call (https://open-meteo.com/en/pricing, read 13 Dec 2026).
MAX_PAST_STEPS = 14 * 24 * 4
# How long the read of the newest saved step may take before two days are asked for.
NEWEST_ACTUAL_READ_SECONDS = 5.0

# What makes one request fail without stopping the others: the fetch itself, a body that
# isn't JSON, or the bucket refusing the save.
_PART_ERRORS = (
    *fetching.FETCH_ERRORS,
    json.JSONDecodeError,
    UnicodeDecodeError,
    *STORE_ERRORS,
)
# What a saved file that can't be read back raises: bad gzip, or a body that doesn't validate.
_FILE_ERRORS = (pydantic.ValidationError, OSError, EOFError, zlib.error)


class _Answer(pydantic.BaseModel):
    """Base for Open-Meteo answers: fields the job doesn't use are ignored."""

    model_config = pydantic.ConfigDict(extra="ignore")


class _Series(_Answer):
    """Values over time: no time twice, and every list as long as `time` (epoch seconds, UTC)."""

    time: list[FeedEpoch]

    @pydantic.model_validator(mode="after")
    def _lines_up(self) -> Self:
        """Refuse a series with a repeated time or value lists that don't line up with its times.

        A repeated time would give two rows with one key, which the upsert refuses.
        """
        if len(set(self.time)) != len(self.time):
            raise ValueError("a time appears more than once")
        for name, values in self:
            if len(values) != len(self.time):
                raise ValueError(f"{name} has {len(values)} values for {len(self.time)} times")
        return self


class _MinutelySeries(_Series):
    """The main forecast's 15-minute variables; any value can be null."""

    temperature_2m: list[float | None]
    apparent_temperature: list[float | None]
    precipitation: list[float | None]
    rain: list[float | None]
    snowfall: list[float | None]
    weather_code: list[int | None]
    wind_speed_10m: list[float | None]
    wind_gusts_10m: list[float | None]
    relative_humidity_2m: list[float | None]
    is_day: list[bool | None]


class _HourlySeries(_Series):
    """The hourly rain probability and cloud cover, both in %."""

    precipitation_probability: list[float | None]
    cloud_cover: list[float | None]


class _CloudSeries(_Series):
    """The main model's own hourly cloud cover, in %."""

    cloud_cover: list[float | None]


class _MainLocation(_Answer):
    """One grid point of the main forecast answer."""

    minutely_15: _MinutelySeries


class _HappenedLocation(_MainLocation):
    """One grid point of a main answer that can give `weather_actuals` rows: it has cloud cover.

    An answer saved before 14 Dec 2026 has none. Its rows would carry no cloud
    cover and wipe the one already saved, so it gives no rows at all.
    """

    hourly: _CloudSeries


class _ProbabilityLocation(_Answer):
    """One grid point of the rain-probability answer."""

    hourly: _HourlySeries


class _ModelRun(_Answer):
    """A model's run-times answer (epoch seconds)."""

    last_run_initialisation_time: FeedEpoch
    last_run_availability_time: FeedEpoch


# An answer covering the whole grid has exactly one location per point, in request order.
type _Grid[T] = Annotated[list[T], pydantic.Field(min_length=len(GRID), max_length=len(GRID))]
_MAIN = pydantic.TypeAdapter(_Grid[_MainLocation])
_HAPPENED = pydantic.TypeAdapter(_Grid[_HappenedLocation])
_PROBABILITY = pydantic.TypeAdapter(_Grid[_ProbabilityLocation])
_RUN = pydantic.TypeAdapter(_ModelRun)


def _floor(moment: datetime.datetime) -> datetime.datetime:
    """The 15-minute step at or before `moment`."""
    return _EPOCH + (moment - _EPOCH) // STEP * STEP


async def _past_steps(
    beat: datetime.datetime,
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> int:
    """How many past 15-minute steps the beat's main request asks for.

    Two days as a rule. When the newest step in `weather_actuals` is older than
    that (a first run, or a long outage), back to that step, so one fetch closes
    the hole; never more than two weeks. If the table is empty or can't be read in
    time, two days: the fetch must carry on through a database outage.
    """
    try:
        async with asyncio.timeout(NEWEST_ACTUAL_READ_SECONDS), session_factory() as session:
            newest = await session.scalar(
                sqlalchemy.select(sqlalchemy.func.max(WeatherActual.target_time))
            )
    # OSError covers the timeout too: TimeoutError is one.
    except sqlalchemy.exc.SQLAlchemyError, OSError:
        log.exception("newest_actual_read_failed", beat=beat.isoformat())
        return ACTUALS_PAST_STEPS
    if newest is None:
        return ACTUALS_PAST_STEPS
    return min(max((beat - newest) // STEP, ACTUALS_PAST_STEPS), MAX_PAST_STEPS)


def _requests(past_steps: int) -> list[tuple[str, str, dict[str, str] | None]]:
    """The five requests of one fetch, as (part name, URL, query parameters).

    The main request reaches `past_steps` 15-minute steps back, and as many whole
    hours of the model's own cloud cover as cover those steps.
    """
    main = {
        **_GRID_PARAMS,
        "models": "meteofrance_seamless",
        "minutely_15": ",".join(MINUTELY_COLUMNS.values()),
        "past_minutely_15": str(past_steps),
        "forecast_minutely_15": "192",
        "hourly": "cloud_cover",
        "past_hours": str(-(-past_steps // 4)),
        "forecast_hours": "1",
    }
    probability = {
        **_GRID_PARAMS,
        "models": "best_match",
        "hourly": "precipitation_probability,cloud_cover",
        "past_hours": "2",
        "forecast_hours": "48",
    }
    return [
        (MAIN_PART, FORECAST_URL, main),
        (PROBABILITY_PART, FORECAST_URL, probability),
        *((f"meta_{model}", META_URL.format(model=model), None) for model in RUN_MODELS),
    ]


def _folder(beat: datetime.datetime) -> str:
    """The beat's folder in the bucket, e.g. `weather/2026/12/12/20261212T1350Z/`."""
    beat = beat.astimezone(datetime.UTC)
    return f"{WEATHER_PREFIX}{beat:%Y/%m/%d}/{beat:%Y%m%dT%H%MZ}/"


def weather_name(beat: datetime.datetime, part: str) -> str:
    """The object name one part of a beat's fetch is saved under."""
    return f"{_folder(beat)}{part}.json.gz"


def _utc(epoch: int) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(epoch, datetime.UTC)


def _reason(error: Exception) -> str:
    """A one-line reason for a failed part, e.g. `ConnectError: connection refused`."""
    return f"{type(error).__name__}: {error}".splitlines()[0]


def _publish_time(meta_body: bytes) -> datetime.datetime | None:
    """When the model run in a run-times answer was published; None if the answer is malformed."""
    try:
        return _utc(_RUN.validate_json(meta_body).last_run_availability_time)
    except pydantic.ValidationError:
        return None


async def fetch_weather(
    beat: datetime.datetime,
    *,
    client: httpx2.AsyncClient,
    store: ObjectStore,
    run_log: fetching.RunLog,
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    """Fetch and save the beat's five answers at once, record one outcome, then build the rows.

    First reads how far back the weather that happened is missing, to size the main
    request (see `_past_steps`).
    The five parts run side by side, so the run-times answers are read at nearly the
    same moment as the forecast they describe; a part that fails doesn't stop the
    others. The outcome is a success only if this call fetched all five and each is
    in the bucket (saved now, or already saved by the other copy). The rows are built
    whatever happened, because the other copy may have saved what this one missed.
    A bucket error while building is logged; only a database error raises.
    """
    requests = _requests(await _past_steps(beat, session_factory))
    async with asyncio.TaskGroup() as group:
        tasks = {
            part: group.create_task(_fetch_and_save(beat, part, url, params, client, store))
            for part, url, params in requests
        }
    results = {part: task.result() for part, task in tasks.items()}
    saved = {part: result for part, result in results.items() if isinstance(result, _Saved)}
    problems = [f"{part}: {result}" for part, result in results.items() if isinstance(result, str)]
    if problems:
        await run_log.failed(Feed.WEATHER, beat, "; ".join(problems))
    else:
        await run_log.succeeded(
            Feed.WEATHER,
            beat,
            saved=saved[MAIN_PART].created,
            data_timestamp=_publish_time(saved[DATA_TIMESTAMP_PART].body),
        )
    try:
        await build_weather_rows(beat, store=store, session_factory=session_factory)
    except STORE_ERRORS:
        log.exception("weather_rows_build_failed", beat=beat.isoformat())


@dataclasses.dataclass(frozen=True)
class _Saved:
    """One part's answer as fetched, and whether this call created its file."""

    body: bytes
    created: bool


async def _fetch_and_save(
    beat: datetime.datetime,
    part: str,
    url: str,
    params: dict[str, str] | None,
    client: httpx2.AsyncClient,
    store: ObjectStore,
) -> _Saved | str:
    """Fetch one part and save it right away; on an expected failure, a one-line reason.

    Catches its own errors, so one failing part never cancels the others in the group.
    """
    try:
        body = await fetching.get(client, url, params)
        json.loads(body)
        created = await store.create(weather_name(beat, part), gzip.compress(body, mtime=0))
    except _PART_ERRORS as error:
        return _reason(error)
    return _Saved(body, created)


async def _load[T](
    store: ObjectStore, names: set[str], name: str, adapter: pydantic.TypeAdapter[T]
) -> T | None:
    """A saved file, unzipped and validated; None if it isn't there or doesn't validate."""
    if name not in names:
        return None
    data = await store.read(name)
    try:
        return adapter.validate_json(gzip.decompress(data))
    except _FILE_ERRORS:
        log.exception("weather_file_invalid", name=name)
        return None


def _forecast_rows(
    beat: datetime.datetime,
    main: list[_MainLocation],
    probability: list[_ProbabilityLocation] | None,
) -> list[dict[str, Any]]:
    """One row per grid point and 15-minute step, from two hours before the beat's step on.

    Older steps in the answer are there for `weather_actuals` only. Rain
    probability and cloud cover go only on steps that are one of the hourly
    answer's times, for the same point; everywhere else they stay NULL.
    """
    first = int((_floor(beat) - FORECAST_PAST_STEPS * STEP).timestamp())
    rows = []
    for point, ((latitude, longitude), location) in enumerate(zip(GRID, main, strict=True)):
        hourly: dict[int, tuple[float | None, float | None]] = {}
        if probability is not None:
            series = probability[point].hourly
            hourly = dict(
                zip(
                    series.time,
                    zip(series.precipitation_probability, series.cloud_cover, strict=True),
                    strict=True,
                )
            )
        minutely = location.minutely_15
        for step, epoch in enumerate(minutely.time):
            if epoch < first:
                continue
            chance, cloud = hourly.get(epoch, (None, None))
            rows.append(
                {
                    "fetched_at": beat,
                    **_step_values(point, latitude, longitude, minutely, step),
                    "precipitation_probability_pct": chance,
                    "cloud_cover_pct": cloud,
                }
            )
    return rows


def _step_values(
    point: int, latitude: float, longitude: float, minutely: _MinutelySeries, step: int
) -> dict[str, Any]:
    """The columns a forecast row and an actuals row share, for one point and one step."""
    return {
        "point": point,
        "target_time": _utc(minutely.time[step]),
        "latitude": latitude,
        "longitude": longitude,
        **{
            column: getattr(minutely, variable)[step]
            for column, variable in MINUTELY_COLUMNS.items()
        },
    }


def _actual_rows(beat: datetime.datetime, main: list[_HappenedLocation]) -> list[dict[str, Any]]:
    """One `weather_actuals` row per grid point and step up to the beat.

    Cloud cover is the main model's own and hourly, so it goes only on whole-hour
    steps, like in the rows the history load wrote.
    """
    last = int(beat.timestamp())
    rows = []
    for point, ((latitude, longitude), location) in enumerate(zip(GRID, main, strict=True)):
        cloud = dict(zip(location.hourly.time, location.hourly.cloud_cover, strict=True))
        minutely = location.minutely_15
        rows += [
            {
                **_step_values(point, latitude, longitude, minutely, step),
                "cloud_cover_pct": cloud.get(epoch),
            }
            for step, epoch in enumerate(minutely.time)
            if epoch <= last
        ]
    return rows


async def build_weather_rows(
    beat: datetime.datetime,
    *,
    store: ObjectStore,
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> int:
    """Upsert the beat's forecast, model-run and weather-that-happened rows from its saved files.

    Reads only the files that are there; a file that doesn't validate is logged and
    treated as missing. Without the main forecast there are no forecast rows, but
    the model-run rows are still written. The main file gives `weather_actuals`
    rows only if it also carries the model's cloud cover; if it doesn't, that is
    logged and the forecast rows are built all the same. Writes everything in one
    transaction, so building a beat again gives the same rows. Returns the number
    of forecast rows.
    """
    names = set(await store.list_names(_folder(beat)))
    main = await _load(store, names, weather_name(beat, MAIN_PART), _MAIN)
    probability = await _load(store, names, weather_name(beat, PROBABILITY_PART), _PROBABILITY)
    forecasts = [] if main is None else _forecast_rows(beat, main, probability)
    happened = (
        None
        if main is None
        else await _load(store, names, weather_name(beat, MAIN_PART), _HAPPENED)
    )
    actuals = [] if happened is None else _actual_rows(beat, happened)
    runs = []
    for model in RUN_MODELS:
        run = await _load(store, names, weather_name(beat, f"meta_{model}"), _RUN)
        if run is not None:
            runs.append(
                {
                    "fetched_at": beat,
                    "model": model,
                    "run_started_at": _utc(run.last_run_initialisation_time),
                    "run_published_at": _utc(run.last_run_availability_time),
                }
            )
    async with session_factory() as session, session.begin():
        await db.upsert(session, WeatherForecast, forecasts)
        await db.upsert(session, WeatherModelRun, runs)
        await db.upsert(session, WeatherActual, actuals)
    log.info(
        "weather_rows_built",
        beat=beat.isoformat(),
        forecasts=len(forecasts),
        model_runs=len(runs),
        actuals=len(actuals),
    )
    return len(forecasts)
