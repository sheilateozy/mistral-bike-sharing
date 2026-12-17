"""Backfill past weather from Open-Meteo: forecasts as they were issued, and what happened.

**Forecasts** (`weather_forecasts`, `weather_model_runs`). Open-Meteo's Single
Runs API returns one past model run exactly as it was issued. It keeps one run
every 3 hours, so the backfill has a forecast every 3 hours where the live
collector has one every hour. Each run is asked for with the collector's own
grid points, variables and units, and its rows are built by the collector's own
row builder.

A row's `fetched_at` must be a time when the forecast was really available, or a
model trained on it would learn from information it could not have had. Open-Meteo
does not record when a past run was published, so every run is taken to be known
`AVAILABLE_AFTER` (6 hours) after it started. On 12 Dec 2026 the collector measured
the slowest of the three models at 2 h 49 min to 5 h 15 min, so 6 hours is on the
safe side: a backfilled forecast is a little older than the one the live collector
would have had, never newer. `run_published_at` holds that same assumed time.
Rain probability is not kept for past runs, so it is NULL on every backfilled row.

**What happened** (`weather_actuals`). Open-Meteo's Historical Forecast API joins
the first hours of each run into one series: the best record of the weather that
occurred, known only afterwards. It goes to its own table so it can't be mistaken
for a forecast.

Every answer is saved gzipped, as it arrived, in a local folder before any row is
built, so the rows can be rebuilt without asking Open-Meteo again.
"""

import asyncio
import collections
import contextlib
import dataclasses
import datetime
import gzip
import json
import pathlib
from collections.abc import Hashable, Sequence
from typing import Any, cast

import httpx2
import pydantic
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib.backfill.loading import bulk_save
from velib.collector.feeds import weather
from velib.shared.database_tables import WeatherActual, WeatherForecast, WeatherModelRun

log = structlog.get_logger()

SINGLE_RUNS_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
HISTORICAL_FORECAST_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
FORECASTS_SOURCE = "open-meteo:single-runs:meteofrance_seamless"
ACTUALS_SOURCE = "open-meteo:historical-forecast:meteofrance_seamless"
FORECASTS_DATASET = "weather_forecasts"
ACTUALS_DATASET = "weather_actuals"

RUN_EVERY = datetime.timedelta(hours=3)
AVAILABLE_AFTER = datetime.timedelta(hours=6)
# A live fetch holds the steps from 2 hours before it to 48 hours after it.
PAST = datetime.timedelta(hours=2)
AHEAD = datetime.timedelta(hours=48)
# Steps to ask a run for, counted from its start: enough to reach `AHEAD` past `AVAILABLE_AFTER`.
_RUN_HOURS = (AVAILABLE_AFTER + AHEAD) // datetime.timedelta(hours=1)
# ARPEGE starts a run every 6 hours; the two AROME models every 3 (and more often).
_ARPEGE = "meteofrance_arpege_europe"
_ARPEGE_EVERY_HOURS = 6
# Open-Meteo's free limit is 5,000 calls an hour, and it counts one request for nine
# points and twelve variables as about 11 calls. One request every 9 seconds is 4,300.
# The daily limit of 10,000 calls is not enforced here: it allows about 900 runs
# (112 days of history) in one day, so fetch a longer range over several days.
PAUSE_SECONDS = 9.0
# The Historical Forecast series for the newest days can still change as later runs arrive.
_ACTUALS_SETTLE_DAYS = 2
# Longer date ranges count as more calls; two weeks is the longest that counts once.
_ACTUALS_DAYS = 14
_DAY = datetime.timedelta(days=1)

_SERIES_PARAMS = {
    **weather.GRID_PARAMS,
    "models": "meteofrance_seamless",
    "minutely_15": ",".join(weather.MINUTELY_COLUMNS.values()),
    "hourly": "precipitation_probability,cloud_cover",
}
# A past run is read from Open-Meteo's cold archive: an answer for nine points took 5 to
# 60 seconds when measured. The collector's 10-second, three-try fetch gives up too soon and
# its retries add load, so the backfill asks once and waits; a failed run is retried on rerun.
ANSWER_SECONDS = 180.0
_ANSWER_ERRORS = (httpx2.HTTPError, json.JSONDecodeError, UnicodeDecodeError)
_ACTUAL_COLUMNS = tuple(
    column.name for column in cast(sqlalchemy.Table, WeatherActual.__table__).columns
)


def _run_name(run: datetime.datetime) -> str:
    """A run's name in file names and in `backfill_log.batch`, e.g. `2026-11-10T03:00Z`."""
    return f"{run.astimezone(datetime.UTC):%Y-%m-%dT%H:%MZ}"


def run_file(folder: pathlib.Path, run: datetime.datetime) -> pathlib.Path:
    """Where the saved answer for the run started at `run` lives under `folder`."""
    return folder / "single_runs" / f"{_run_name(run).replace(':', '')}.json.gz"


def _runs(first: datetime.datetime, last: datetime.datetime) -> list[datetime.datetime]:
    """The run start times from `first` to `last`, 3 hours apart.

    Raises ValueError if `first` isn't a run start time (00, 03, ... 21 UTC).
    """
    midnight = first.astimezone(datetime.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    if (first - midnight) % RUN_EVERY:
        raise ValueError(f"{first.isoformat()} is not a run start time (every 3 hours from 00 UTC)")
    return [first + RUN_EVERY * step for step in range((last - first) // RUN_EVERY + 1)]


async def _fetch_to(
    file: pathlib.Path, client: httpx2.AsyncClient, url: str, params: dict[str, str]
) -> bool:
    """Fetch one answer and save it gzipped at `file`; False (logged) if the fetch failed.

    The file appears only once it is complete, so a stopped run never leaves half a file.
    """
    try:
        response = await client.get(url, params=params, timeout=ANSWER_SECONDS)
        response.raise_for_status()
        body = response.content
        json.loads(body)
    except _ANSWER_ERRORS as error:
        log.warning("past_weather_fetch_failed", file=file.name, error=repr(error))
        return False
    file.parent.mkdir(parents=True, exist_ok=True)
    partial = file.with_suffix(".partial")
    partial.write_bytes(gzip.compress(body, mtime=0))
    partial.rename(file)
    return True


async def fetch_runs(
    first: datetime.datetime,
    last: datetime.datetime,
    *,
    client: httpx2.AsyncClient,
    folder: pathlib.Path,
    pause_seconds: float = PAUSE_SECONDS,
) -> int:
    """Download every run from `first` to `last` that isn't saved under `folder` yet.

    Returns how many were saved. A run Open-Meteo doesn't have, or a fetch that
    fails, is logged and skipped: run this again to retry it. Waits
    `pause_seconds` after each request to stay inside the free hourly limit.
    """
    saved = 0
    for run in _runs(first, last):
        file = run_file(folder, run)
        if file.exists():
            continue
        params = {
            **_SERIES_PARAMS,
            "run": f"{run.astimezone(datetime.UTC):%Y-%m-%dT%H:%M}",
            "forecast_minutely_15": str(_RUN_HOURS * 4),
            "forecast_hours": str(_RUN_HOURS),
        }
        saved += await _fetch_to(file, client, SINGLE_RUNS_URL, params)
        await asyncio.sleep(pause_seconds)
    return saved


def _series_rows(known_at: datetime.datetime, body: bytes) -> list[dict[str, Any]]:
    """The collector's forecast rows for a saved answer, stamped as fetched at `known_at`.

    Raises pydantic.ValidationError if the answer isn't the shape the collector accepts.
    """
    return weather.forecast_rows(
        known_at,
        weather.MAIN_FORECAST.validate_json(body),
        weather.PROBABILITY_FORECAST.validate_json(body),
    )


def _run_rows(
    run: datetime.datetime, body: bytes
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The forecast rows and the model-run rows of one saved run."""
    known_at = run + AVAILABLE_AFTER
    forecasts = [
        row
        for row in _series_rows(known_at, body)
        if known_at - PAST <= row["target_time"] < known_at + AHEAD
    ]
    models = [
        model
        for model in weather.RUN_MODELS
        if model != _ARPEGE or run.astimezone(datetime.UTC).hour % _ARPEGE_EVERY_HOURS == 0
    ]
    runs = [
        {
            "fetched_at": known_at,
            "model": model,
            "run_started_at": run,
            "run_published_at": known_at,
        }
        for model in models
    ]
    return forecasts, runs


@dataclasses.dataclass
class _RunBatch:
    """The rows of a few runs, ready to load together."""

    forecasts: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    model_runs: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    # Each run's name and row count, by the `fetched_at` its rows carry.
    built: dict[datetime.datetime, tuple[str, int]] = dataclasses.field(default_factory=dict)


def _read_batch(folder: pathlib.Path, runs: Sequence[datetime.datetime]) -> _RunBatch:
    """Build the rows of the saved `runs`, skipping a run with no file or an invalid one."""
    batch = _RunBatch()
    for run in runs:
        file = run_file(folder, run)
        if not file.exists():
            continue
        try:
            rows, model_runs = _run_rows(run, gzip.decompress(file.read_bytes()))
        except pydantic.ValidationError:
            log.exception("past_run_invalid", file=file.name)
            continue
        if rows:
            batch.forecasts += rows
            batch.model_runs += model_runs
            batch.built[rows[0]["fetched_at"]] = (_run_name(run), len(rows))
    return batch


async def _write_batch(
    session: sqlalchemy.ext.asyncio.AsyncSession, batch: _RunBatch, *, staged: bool
) -> int:
    """Add the batch's new rows and one log row per run; returns the forecast rows added."""
    if staged:
        new = await bulk_save.merge_staged(
            session, WeatherForecast, expected=len(batch.forecasts), count_by="fetched_at"
        )
    else:
        new = collections.Counter[Hashable]()
        for known_at in batch.built:
            new[known_at] = await bulk_save.insert_new(
                session,
                WeatherForecast,
                [row for row in batch.forecasts if row["fetched_at"] == known_at],
            )
    await bulk_save.insert_new(session, WeatherModelRun, batch.model_runs)
    for known_at, (name, rows_built) in batch.built.items():
        session.add(
            bulk_save.log_entry(
                dataset=FORECASTS_DATASET,
                source=FORECASTS_SOURCE,
                batch=name,
                times=[known_at] * rows_built,
                rows_inserted=new[known_at],
            )
        )
        log.info("past_run_loaded", run=name, rows=rows_built, inserted=new[known_at])
    return sum(new.values())


async def load_runs(
    first: datetime.datetime,
    last: datetime.datetime,
    *,
    folder: pathlib.Path,
    session_factory: bulk_save.SessionFactory,
    before: datetime.datetime,
    bulk: bulk_save.Bulk | None = None,
    again: bool = False,
    runs_per_batch: int = 8,
) -> int:
    """Load the saved runs from `first` to `last` into the forecast tables; returns rows added.

    `before` is the collector's first weather fetch: a run that was only known at
    or after it is not loaded, so backfilled and live forecasts never share a
    period. A run with no saved file, or whose file doesn't validate, is logged and
    skipped. A run an earlier call logged is skipped unless `again` is set. A row
    already in the table is never changed. Runs are loaded `runs_per_batch` at a
    time, each batch in one transaction with one log row per run. With `bulk`, a
    batch's forecast rows travel as one file that the database imports itself. Only
    one bulk load of the table may run at a time: a second raises
    bulk_save.AlreadyRunningError.
    """
    lock = (
        bulk_save.only_run(session_factory, WeatherForecast) if bulk else contextlib.nullcontext()
    )
    async with lock:
        done = (
            set() if again else await bulk_save.logged_batches(session_factory, FORECASTS_DATASET)
        )
        wanted = [
            run
            for run in _runs(first, last)
            if _run_name(run) not in done and run + AVAILABLE_AFTER < before
        ]
        added = 0
        for start in range(0, len(wanted), runs_per_batch):
            batch = _read_batch(folder, wanted[start : start + runs_per_batch])
            if not batch.forecasts:
                continue
            if bulk:
                await bulk_save.stage(bulk, WeatherForecast, batch.forecasts)
            async with session_factory() as session, session.begin():
                added += await _write_batch(session, batch, staged=bulk is not None)
        if bulk:
            await bulk_save.drop_stages(session_factory, [WeatherForecast])
    return added


async def backfill_actuals(
    first: datetime.date,
    last: datetime.date,
    *,
    client: httpx2.AsyncClient,
    folder: pathlib.Path,
    session_factory: bulk_save.SessionFactory,
) -> int:
    """Fetch and load the weather that happened on the UTC days `first` to `last`; returns rows added.

    Works two weeks at a time. An answer already saved under `folder` is not
    fetched again, and one that doesn't validate is logged and skipped. Raises
    ValueError unless `last` ended at least two full days ago (UTC): the answer for
    a newer day can still hold forecasts, and a saved answer is never refreshed.
    """
    if last > datetime.datetime.now(datetime.UTC).date() - _DAY * (_ACTUALS_SETTLE_DAYS + 1):
        raise ValueError(f"{last.isoformat()} did not end two full days ago (UTC)")
    added = 0
    for start in (first + _DAY * days for days in range(0, (last - first).days + 1, _ACTUALS_DAYS)):
        end = min(start + _DAY * (_ACTUALS_DAYS - 1), last)
        batch = f"{start.isoformat()}..{end.isoformat()}"
        file = folder / "actuals" / f"{start.isoformat()}_{end.isoformat()}.json.gz"
        params = {**_SERIES_PARAMS, "start_date": start.isoformat(), "end_date": end.isoformat()}
        if not (file.exists() or await _fetch_to(file, client, HISTORICAL_FORECAST_URL, params)):
            continue
        # The collector's row builder stamps a fetch time on every row; the actuals
        # table has no such column, so it is dropped again here.
        unused_fetch_time = datetime.datetime.combine(start, datetime.time(), datetime.UTC)
        try:
            series = _series_rows(unused_fetch_time, gzip.decompress(file.read_bytes()))
        except pydantic.ValidationError:
            log.exception("actuals_invalid", file=file.name)
            continue
        rows = [{column: row[column] for column in _ACTUAL_COLUMNS} for row in series]
        if not rows:
            continue
        async with session_factory() as session, session.begin():
            inserted = await bulk_save.insert_new(session, WeatherActual, rows)
            session.add(
                bulk_save.log_entry(
                    dataset=ACTUALS_DATASET,
                    source=ACTUALS_SOURCE,
                    batch=batch,
                    times=[row["target_time"] for row in rows],
                    rows_inserted=inserted,
                )
            )
        added += inserted
        log.info("actuals_loaded", batch=batch, rows=len(rows), inserted=inserted)
    return added
