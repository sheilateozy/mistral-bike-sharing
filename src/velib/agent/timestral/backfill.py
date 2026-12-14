"""Back-fills Timestral's forecasts for past hourly clocks into files, one file per model call.

    uv run python -m velib.agent.timestral.backfill --database-url-file FILE --out DIR \\
        --first 2026-11-03T09:00Z --last 2026-12-14T05:00Z --commit SHA

Each call is the repo's own path, with the clock moved: `build_inputs` as of the
clock, then `forecaster.forecast` with every covariate group. Nothing here reads
the database itself, so what a call sees is exactly what `build_inputs` reads at
that clock.

A finished call is one Parquet file, written under a temporary name and then
renamed, so a file that exists is whole. A restart skips every file that exists
and never computes it again. The database is only read.
"""

import argparse
import asyncio
import dataclasses
import datetime
import importlib.resources
import json
import os
import pathlib
import time
import tomllib
import zoneinfo
from collections.abc import Callable, Sequence
from typing import Any, Final

import numpy
import pyarrow
import pyarrow.parquet
import sqlalchemy.ext.asyncio
import structlog

from velib import db, logs
from velib.agent.timestral import forecaster, inputs

log = structlog.get_logger()

PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
HOUR: Final = datetime.timedelta(hours=1)
STATIONS_FILE: Final = "day_stations.toml"
# The first stations of the file are the development set.
DEVELOPMENT_SET: Final = 10
# Clocks from this Paris hour to this one, both included, are "daytime".
DAY_FIRST_HOUR: Final = 6
DAY_LAST_HOUR: Final = 19
MANIFEST: Final = "manifest.json"
TIMINGS: Final = "timings.jsonl"
# The manifest keys a restart must agree with; anything else may change.
_FIXED_SETTINGS: Final = (
    "model_repo",
    "model_revision",
    "levels",
    "covariate_groups",
    "symmetric_averaging",
    "horizon_hours",
    "stations",
)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def day_stations() -> list[int]:
    """The station ids in `day_stations.toml`, ranked; the first ten are the development set."""
    text = importlib.resources.files("velib.agent").joinpath(STATIONS_FILE).read_text("utf-8")
    return [int(station["id"]) for station in tomllib.loads(text)["station"]]


@dataclasses.dataclass(frozen=True)
class Job:
    """One model call: a group of stations at one clock.

    Attributes:
        group: `dev` (the development set), `rest` (the other stations) or `all`.
        station_ids: The stations, in the file's order.
        as_of: The clock, on a whole hour, in UTC.
    """

    group: str
    station_ids: tuple[int, ...]
    as_of: datetime.datetime

    @property
    def file_name(self) -> str:
        """The file this call's forecast is saved in, under the output folder."""
        return f"runs/{self.as_of:%Y-%m-%d}/{self.as_of:%Y%m%dT%H%MZ}_{self.group}.parquet"


def is_daytime(clock: datetime.datetime) -> bool:
    """Whether `clock` is a whole Paris hour from 06:00 to 19:00."""
    return DAY_FIRST_HOUR <= clock.astimezone(PARIS).hour <= DAY_LAST_HOUR


def plan_jobs(
    station_ids: Sequence[int],
    first: datetime.datetime,
    last: datetime.datetime,
    recent_from: datetime.date,
    development_set: int = DEVELOPMENT_SET,
) -> list[Job]:
    """Every call for the whole hours from `first` to `last`, the most useful first.

    1. The development set at the daytime clocks of Paris days from `recent_from` on.
    2. The other stations at those same clocks.
    3. All stations at the other clocks from `recent_from` on (nights).
    4. All stations at the clocks of the Paris days before `recent_from`.

    Each step runs its clocks oldest first. Every clock ends up with each station once.
    """
    if first.minute or first.second or first.microsecond or first.tzinfo is None:
        raise ValueError("the first clock must be a whole hour with a time zone")
    clocks = []
    clock = first.astimezone(datetime.UTC)
    while clock <= last:
        clocks.append(clock)
        clock += HOUR
    dev, rest, every = (
        tuple(station_ids[:development_set]),
        tuple(station_ids[development_set:]),
        tuple(station_ids),
    )

    def recent(clock: datetime.datetime) -> bool:
        return clock.astimezone(PARIS).date() >= recent_from

    recent_days = [c for c in clocks if recent(c) and is_daytime(c)]
    return [
        *(Job("dev", dev, c) for c in recent_days),
        *(Job("rest", rest, c) for c in recent_days if rest),
        *(Job("all", every, c) for c in clocks if recent(c) and not is_daytime(c)),
        *(Job("all", every, c) for c in clocks if not recent(c)),
    ]


def forecast_table(result: forecaster.Forecast) -> pyarrow.Table:
    """One row per station, target, step and level of `result`, in long form.

    `step` is the `hours_ahead` of `agent.forecasts`: 1 for the first hour forecast.
    """
    stations, targets, steps, levels = result.values.shape
    s, t, h, p = numpy.meshgrid(
        numpy.arange(stations),
        numpy.arange(targets),
        numpy.arange(steps),
        numpy.arange(levels),
        indexing="ij",
    )
    target_names = numpy.array([target.value for target in forecaster.Target])
    target_hours = numpy.array(
        [hour.astimezone(datetime.UTC).replace(tzinfo=None) for hour in result.target_hours],
        dtype="datetime64[us]",
    )
    count = result.values.size
    return pyarrow.table(
        {
            "station_id": pyarrow.array(
                numpy.array(result.station_ids)[s.ravel()], pyarrow.int64()
            ),
            "as_of": pyarrow.array(
                numpy.full(
                    count,
                    numpy.datetime64(
                        result.as_of.astimezone(datetime.UTC).replace(tzinfo=None), "us"
                    ),
                ),
                pyarrow.timestamp("us", tz="UTC"),
            ),
            "target": pyarrow.array(target_names[t.ravel()]).dictionary_encode(),
            "step": pyarrow.array(h.ravel() + 1, pyarrow.int16()),
            "target_ts": pyarrow.array(target_hours[h.ravel()], pyarrow.timestamp("us", tz="UTC")),
            "level": pyarrow.array(numpy.array(forecaster.LEVELS)[p.ravel()], pyarrow.float64()),
            "value": pyarrow.array(result.values.ravel(), pyarrow.float64()),
        }
    )


def settings(station_ids: Sequence[int]) -> dict[str, Any]:
    """What the run must keep the same from start to finish."""
    return {
        "model_repo": forecaster.MODEL_REPO,
        "model_revision": forecaster.MODEL_REVISION,
        "levels": list(forecaster.LEVELS),
        "covariate_groups": sorted(forecaster.DEFAULT_GROUPS),
        "symmetric_averaging": forecaster.SYMMETRIC_AVERAGING,
        "horizon_hours": inputs.HORIZON_HOURS,
        "stations": list(station_ids),
    }


def write_manifest(out: pathlib.Path, manifest: dict[str, Any]) -> None:
    """Save the manifest, or check it against the one a run before this one saved.

    Raises:
        ValueError: The saved manifest has other settings, so the files would mix two runs.
    """
    path = out / MANIFEST
    if path.exists():
        saved = json.loads(path.read_text())
        changed = [key for key in _FIXED_SETTINGS if saved.get(key) != manifest.get(key)]
        if changed:
            raise ValueError(f"{path} was made with other settings: {changed}")
        manifest = {**saved, **manifest, "first_started_at": saved["first_started_at"]}
    out.mkdir(parents=True, exist_ok=True)
    _write_atomically(path, json.dumps(manifest, indent=2).encode())


async def run_jobs(
    session_factory: SessionFactory,
    model: forecaster.QuantileModel,
    jobs: Sequence[Job],
    out: pathlib.Path,
    timer: Callable[[], float] = time.perf_counter,
) -> int:
    """Run every job whose file is missing; returns how many ran.

    Each job reads its inputs in a session of its own, closed before the model
    runs, and the model runs in a thread. Its file is complete once it exists.
    """
    done = 0
    for job in jobs:
        path = out / job.file_name
        if path.exists():
            continue
        started = timer()
        async with session_factory() as session:
            built = await inputs.build_inputs(session, job.station_ids, job.as_of)
        read = timer()
        result = await asyncio.to_thread(forecaster.forecast, model, built)
        computed = timer()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".partial")
        pyarrow.parquet.write_table(forecast_table(result), temporary, compression="zstd")
        os.replace(temporary, path)
        timing = {
            "as_of": job.as_of.isoformat(),
            "group": job.group,
            "stations": len(job.station_ids),
            "history_hours": len(built.hours),
            "read_s": round(read - started, 3),
            "forecast_s": round(computed - read, 3),
            "finished_at": datetime.datetime.now(datetime.UTC).isoformat(),
        }
        with (out / TIMINGS).open("a") as timings:
            timings.write(json.dumps(timing) + "\n")
        done += 1
        log.info("forecast_saved", **timing)
    return done


def _write_atomically(path: pathlib.Path, data: bytes) -> None:
    """Write `data` to `path` so a reader sees the old file or the new one, never half."""
    temporary = path.with_name(path.name + ".partial")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _clock(text: str) -> datetime.datetime:
    """An ISO time with a time zone, as given on the command line."""
    moment = datetime.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError("give the time zone, for example 2026-11-03T09:00Z")
    return moment.astimezone(datetime.UTC)


async def _main(arguments: argparse.Namespace) -> int:
    """Run the back-fill described by the command line."""
    stations = day_stations()
    jobs = plan_jobs(stations, arguments.first, arguments.last, arguments.recent_from)
    if arguments.limit is not None:
        jobs = jobs[: arguments.limit]
    write_manifest(
        arguments.out,
        {
            **settings(stations),
            "model_name": "Timestral-209M",
            "development_set": DEVELOPMENT_SET,
            "first_clock": arguments.first.isoformat(),
            "last_clock": arguments.last.isoformat(),
            "recent_from": arguments.recent_from.isoformat(),
            "repo_commit": arguments.commit,
            "first_started_at": datetime.datetime.now(datetime.UTC).isoformat(),
            "file_columns": [
                "station_id",
                "as_of",
                "target",
                "step",
                "target_ts",
                "level",
                "value",
            ],
        },
    )
    url = arguments.database_url_file.read_text().strip()
    engine = db.make_engine(url)
    try:
        model = forecaster.load_model()
        ran = await run_jobs(db.make_session_factory(engine), model, jobs, arguments.out)
    finally:
        await engine.dispose()
    log.info("backfill_finished", ran=ran, jobs=len(jobs))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--database-url-file",
        type=pathlib.Path,
        required=True,
        help="a file holding the URL of the database to read (it is never printed)",
    )
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--first", type=_clock, required=True, help="the first clock, UTC")
    parser.add_argument("--last", type=_clock, required=True, help="the last clock, UTC")
    parser.add_argument(
        "--recent-from",
        type=datetime.date.fromisoformat,
        default=datetime.date(2026, 11, 20),
        help="the first Paris day whose clocks go first",
    )
    parser.add_argument("--commit", required=True, help="the repo commit, saved in the manifest")
    parser.add_argument("--limit", type=int, help="run only the first N jobs of the plan")
    arguments = parser.parse_args(argv)
    logs.configure_logging("INFO")
    return asyncio.run(_main(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
