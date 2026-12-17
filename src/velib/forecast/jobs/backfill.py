"""Back-fills Timestral's hourly forecasts for past clocks: one file per model call.

    python -m velib.forecast.jobs.backfill --database-url-env DATABASE_URL \\
        --out gs://BUCKET/forecast-backfill/LABEL --first 2026-11-19T23:00Z \\
        --last 2026-12-14T06:00Z --worker 0 --workers 2 --commit SHA

What the hourly design reads: for each station and clock hour, the next 3 hours
of bikes available, pick-ups and returns, at Timestral's 21 quantile knots. The
model is asked 24 hours, as when its accuracy was measured, and the first 3 kept. Each
call is the repo's own path with the clock moved: `build_inputs` as of the clock
(the whole history, every covariate group), then `timestral.forecast`. Nothing
here reads the database itself.

The database session is forced read-only, with one connection and a statement
timeout, whatever the URL's login may do. A finished call is one write-once
object in the store, so a worker that restarts lists what exists and skips it,
and two workers can never write the same call twice. `--out` is a `gs://`
bucket prefix or a local folder.
"""

import argparse
import asyncio
import dataclasses
import datetime
import importlib.resources
import io
import json
import os
import pathlib
import time
import tomllib
from collections.abc import Callable, Sequence
from typing import Any, Final

import numpy
import pyarrow
import pyarrow.parquet
import sqlalchemy.ext.asyncio
import structlog

from velib.forecast.model import timestral, timestral_inputs
from velib.shared import database, logs, raw_files

log = structlog.get_logger()

HOUR: Final = datetime.timedelta(hours=1)
STATIONS_FILE: Final = "day_stations.toml"
# The first stations of the file are the development set.
DEVELOPMENT_SET: Final = 10
# The hourly design acts on the next 3 hours.
STEPS: Final = 3
# Hours the model is asked for. Timestral's numbers for the first hours change
# with how many hours it is asked (by up to 1.9 bikes for 3 against 24), and its
# measured accuracy is for 24-hour asks, so it is asked 24 and the first 3 are kept.
ASKED_STEPS: Final = 24
# Timestral-209M's 21 quantile knots: the tails are where "full" and "empty" are read.
KNOTS: Final = (
    0.01,
    0.05,
    0.10,
    0.15,
    0.20,
    0.25,
    0.30,
    0.35,
    0.40,
    0.45,
    0.50,
    0.55,
    0.60,
    0.65,
    0.70,
    0.75,
    0.80,
    0.85,
    0.90,
    0.95,
    0.99,
)
TARGETS: Final = tuple(timestral.Target)
MANIFEST: Final = "manifest.json"
RUNS: Final = "runs/"
TIMINGS: Final = "timings/"
# Per statement, in milliseconds. A whole history for 50 stations reads in under 1 s.
STATEMENT_TIMEOUT_MS: Final = 60_000
# The manifest keys a restart must agree with; anything else may change.
_FIXED_SETTINGS: Final = (
    "asked_steps",
    "model_repo",
    "model_revision",
    "levels",
    "targets",
    "steps",
    "covariate_groups",
    "symmetric_averaging",
    "stations",
)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def day_stations() -> list[int]:
    """The station ids in `day_stations.toml`, in order; the first ten are the development set."""
    text = (
        importlib.resources.files("velib.agent.job.setup")
        .joinpath(STATIONS_FILE)
        .read_text("utf-8")
    )
    return [int(station["id"]) for station in tomllib.loads(text)["station"]]


@dataclasses.dataclass(frozen=True)
class Job:
    """One model call: a group of stations at one clock.

    Attributes:
        group: `dev` (the development set) or `rest` (the other stations).
        station_ids: The stations, in the file's order.
        as_of: The clock, on a whole hour, in UTC.
    """

    group: str
    station_ids: tuple[int, ...]
    as_of: datetime.datetime

    @property
    def name(self) -> str:
        """The object this call's forecast is saved as, under the output prefix."""
        return f"{RUNS}{self.as_of:%Y-%m-%d}/{self.as_of:%Y%m%dT%H%MZ}_{self.group}.parquet"


def plan_jobs(
    station_ids: Sequence[int],
    first: datetime.datetime,
    last: datetime.datetime,
    development_set: int = DEVELOPMENT_SET,
) -> list[Job]:
    """Every call for the whole hours from `first` to `last`: the development set first.

    The development set at every clock, oldest first, then the other stations at
    every clock, oldest first. Every clock ends up with each station once.

    Raises:
        ValueError: `first` is not a whole hour with a time zone.
    """
    if first.tzinfo is None or first.minute or first.second or first.microsecond:
        raise ValueError("the first clock must be a whole hour with a time zone")
    clocks = []
    clock = first.astimezone(datetime.UTC)
    while clock <= last:
        clocks.append(clock)
        clock += HOUR
    dev = tuple(station_ids[:development_set])
    rest = tuple(station_ids[development_set:])
    return [
        *(Job("dev", dev, clock) for clock in clocks),
        *(Job("rest", rest, clock) for clock in clocks if rest),
    ]


def worker_jobs(jobs: Sequence[Job], worker: int, workers: int) -> list[Job]:
    """This worker's share: every `workers`-th job from its own index, in plan order.

    Dealt like cards, so each worker gets early and late clocks alike (a later clock
    has more history and takes longer) and all workers reach the end together.

    Raises:
        ValueError: `worker` is not one of 0 to `workers - 1`.
    """
    if not 0 <= worker < workers:
        raise ValueError(f"worker {worker} is not one of 0 to {workers - 1}")
    return list(jobs[worker::workers])


def first_steps(result: timestral.Forecast) -> timestral.Forecast:
    """`result` cut to the first `STEPS` hours, the ones the hourly design reads."""
    return dataclasses.replace(
        result, values=result.values[:, :, :STEPS], target_hours=result.target_hours[:STEPS]
    )


def forecast_table(result: timestral.Forecast, levels: Sequence[float]) -> pyarrow.Table:
    """One row per station, target, step and level of `result`, in long form.

    `step` is the `hours_ahead` of `agent.forecasts`: 1 for the first hour forecast.
    """
    stations, targets, steps, count_levels = result.values.shape
    s, t, h, p = numpy.meshgrid(
        numpy.arange(stations),
        numpy.arange(targets),
        numpy.arange(steps),
        numpy.arange(count_levels),
        indexing="ij",
    )
    target_names = numpy.array([target.value for target in result.targets])
    target_hours = numpy.array(
        [hour.astimezone(datetime.UTC).replace(tzinfo=None) for hour in result.target_hours],
        dtype="datetime64[us]",
    )
    as_of = numpy.datetime64(result.as_of.astimezone(datetime.UTC).replace(tzinfo=None), "us")
    utc = pyarrow.timestamp("us", tz="UTC")
    return pyarrow.table(
        {
            "station_id": pyarrow.array(
                numpy.array(result.station_ids)[s.ravel()], pyarrow.int64()
            ),
            "as_of": pyarrow.array(numpy.full(result.values.size, as_of), utc),
            "target": pyarrow.array(target_names[t.ravel()]).dictionary_encode(),
            "step": pyarrow.array(h.ravel() + 1, pyarrow.int16()),
            "target_ts": pyarrow.array(target_hours[h.ravel()], utc),
            "level": pyarrow.array(numpy.array(levels)[p.ravel()], pyarrow.float64()),
            "value": pyarrow.array(result.values.ravel(), pyarrow.float64()),
        }
    )


def settings(station_ids: Sequence[int]) -> dict[str, Any]:
    """What every call of one back-fill must share."""
    return {
        "model_repo": timestral.MODEL_REPO,
        "model_revision": timestral.MODEL_REVISION,
        "levels": list(KNOTS),
        "targets": [target.value for target in TARGETS],
        "steps": STEPS,
        "asked_steps": ASKED_STEPS,
        "covariate_groups": sorted(timestral.DEFAULT_GROUPS),
        "symmetric_averaging": timestral.SYMMETRIC_AVERAGING,
        "stations": list(station_ids),
    }


async def save_manifest(
    store: raw_files.ObjectStore, prefix: str, manifest: dict[str, Any]
) -> None:
    """Save the manifest once, or check it against the one already saved.

    Raises:
        ValueError: The saved manifest has other settings, so the files would mix two runs.
    """
    name = prefix + MANIFEST
    if await store.create(name, json.dumps(manifest, indent=2).encode()):
        return
    saved = json.loads(await store.read(name))
    changed = [key for key in _FIXED_SETTINGS if saved.get(key) != manifest.get(key)]
    if changed:
        raise ValueError(f"{name} was made with other settings: {changed}")


async def run_jobs(
    session_factory: SessionFactory,
    model: timestral.QuantileModel,
    jobs: Sequence[Job],
    store: raw_files.ObjectStore,
    prefix: str = "",
    timer: Callable[[], float] = time.perf_counter,
) -> int:
    """Run every job whose object is missing; returns how many ran.

    Each job reads its inputs in a session of its own, closed before the model runs,
    and the model runs in a thread. Its object, once saved, is never written again.
    """
    done = set(await store.list_names(prefix + RUNS))
    ran = 0
    for job in jobs:
        if prefix + job.name in done:
            continue
        started = timer()
        async with session_factory() as session:
            built = await timestral_inputs.build_inputs(
                session, job.station_ids, job.as_of, horizon_hours=ASKED_STEPS
            )
        read = timer()
        result = await asyncio.to_thread(
            timestral.forecast, model, built, levels=KNOTS, targets=TARGETS
        )
        computed = timer()
        result = first_steps(result)
        data = await asyncio.to_thread(_parquet, forecast_table(result, KNOTS))
        timing = {
            "as_of": job.as_of.isoformat(),
            "group": job.group,
            "stations": len(job.station_ids),
            "history_hours": len(built.hours),
            "read_s": round(read - started, 3),
            "forecast_s": round(computed - read, 3),
            "finished_at": datetime.datetime.now(datetime.UTC).isoformat(),
        }
        # The timing goes first: a forecast file then always has its timing, even
        # if the worker is killed between the two writes. Killed before the
        # forecast file, the job runs again and its first timing is kept.
        await store.create(
            prefix + TIMINGS + job.name.removeprefix(RUNS).replace(".parquet", ".json"),
            json.dumps(timing).encode(),
        )
        await store.create(prefix + job.name, data)
        ran += 1
        log.info("forecast_saved", **timing)
    return ran


def _parquet(table: pyarrow.Table) -> bytes:
    """`table` as zstd-compressed parquet bytes."""
    buffer = io.BytesIO()
    pyarrow.parquet.write_table(table, buffer, compression="zstd")
    return buffer.getvalue()


class FolderStore:
    """An `ObjectStore` in a local folder, with the bucket's write-once rule.

    A name is created by writing a temporary file and hard-linking it to the name:
    the link fails if the name exists, so a file that exists is whole.
    """

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root

    def _create(self, name: str, data: bytes) -> bool:
        """Blocking body of `create`."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.partial")
        temporary.write_bytes(data)
        try:
            os.link(temporary, path)
        except FileExistsError:
            return False
        finally:
            temporary.unlink()
        return True

    def _list_names(self, prefix: str) -> list[str]:
        """Blocking body of `list_names`; files whose name starts with a dot are not objects."""
        return sorted(
            name
            for path in self.root.rglob("*")
            if path.is_file()
            and not path.name.startswith(".")
            and (name := path.relative_to(self.root).as_posix()).startswith(prefix)
        )

    async def create(self, name: str, data: bytes) -> bool:
        """Save `data` under `name` unless the name is taken; False means it was taken."""
        return await asyncio.to_thread(self._create, name, data)

    async def list_names(
        self, prefix: str, *, start: str | None = None, end: str | None = None
    ) -> list[str]:
        """Names that begin with `prefix`, sorted, with start <= name < end when given."""
        names = await asyncio.to_thread(self._list_names, prefix)
        return [n for n in names if (start is None or n >= start) and (end is None or n < end)]

    async def read(self, name: str) -> bytes:
        """The file's bytes; FileNotFoundError if there is no such file."""
        return await asyncio.to_thread((self.root / name).read_bytes)


def open_store(out: str) -> tuple[raw_files.ObjectStore, str]:
    """The store and the name prefix for `--out`: `gs://bucket/prefix` or a local folder."""
    if out.startswith("gs://"):
        bucket, _, prefix = out.removeprefix("gs://").partition("/")
        return raw_files.GcsObjectStore(bucket), prefix.rstrip("/") + "/" if prefix else ""
    return FolderStore(pathlib.Path(out)), ""


def read_only_engine(url: str) -> sqlalchemy.ext.asyncio.AsyncEngine:
    """One connection, every transaction read-only, every statement time-limited.

    The settings are sent when the connection opens, so they hold whatever the
    login is allowed to do: this command can't write to the database.
    """
    return sqlalchemy.ext.asyncio.create_async_engine(
        url,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={
            "options": (
                "-c default_transaction_read_only=on"
                f" -c statement_timeout={STATEMENT_TIMEOUT_MS}"
                " -c TimeZone=UTC"
            )
        },
    )


def clock_argument(text: str) -> datetime.datetime:
    """An ISO time with a time zone, as given on the command line."""
    moment = datetime.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError("give the time zone, for example 2026-11-03T09:00Z")
    return moment.astimezone(datetime.UTC)


async def _main(arguments: argparse.Namespace) -> int:
    """Run this worker's share of the back-fill the command line describes."""
    url = os.environ.get(arguments.database_url_env, "")
    if not url:
        log.error("no_database_url", variable=arguments.database_url_env)
        return 2
    stations = day_stations()
    jobs = worker_jobs(
        plan_jobs(stations, arguments.first, arguments.last), arguments.worker, arguments.workers
    )
    if arguments.limit is not None:
        jobs = jobs[: arguments.limit]
    store, prefix = open_store(arguments.out)
    await save_manifest(
        store,
        prefix,
        {
            **settings(stations),
            "model_name": "Timestral-209M",
            "development_set": DEVELOPMENT_SET,
            "first_clock": arguments.first.isoformat(),
            "last_clock": arguments.last.isoformat(),
            "repo_commit": arguments.commit,
            "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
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
    engine = read_only_engine(url)
    try:
        model = await asyncio.to_thread(timestral.load_model)
        ran = await run_jobs(database.make_session_factory(engine), model, jobs, store, prefix)
    finally:
        await engine.dispose()
    log.info("backfill_worker_finished", worker=arguments.worker, ran=ran, jobs=len(jobs))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--database-url-env",
        default="DATABASE_URL",
        help="the environment variable that holds the database URL (never printed)",
    )
    parser.add_argument("--out", required=True, help="gs://bucket/prefix or a local folder")
    parser.add_argument("--first", type=clock_argument, required=True, help="the first clock, UTC")
    parser.add_argument("--last", type=clock_argument, required=True, help="the last clock, UTC")
    parser.add_argument("--worker", type=int, default=0, help="this worker's index, from 0")
    parser.add_argument("--workers", type=int, default=1, help="how many workers share the plan")
    parser.add_argument("--commit", required=True, help="the repo commit, saved in the manifest")
    parser.add_argument("--limit", type=int, help="run only this worker's first N jobs")
    arguments = parser.parse_args(argv)
    logs.configure_logging("INFO")
    return asyncio.run(_main(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
