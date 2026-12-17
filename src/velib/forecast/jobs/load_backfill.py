"""Loads the hourly back-fill's forecast files into `agent.forecast_runs` and `agent.forecasts`.

    uv run python -m velib.forecast.jobs.load_backfill --database-url-env VAR \\
        --files gs://BUCKET/PREFIX --label LABEL [--groups dev] [--max-step 3] [--pause 2]

`--files` is where the back-fill wrote: a bucket prefix, or a local folder
holding a copy. What goes in, per station and clock, for steps 1 to `--max-step`:
all three targets at all 21 of Timestral's knots (`tables.KNOTS`), because the
hourly design reads the tails: bikes available for the chance a station fills or
empties, pick-ups and returns for the anomaly trigger (trips at or below the 0.01
level, or above the 0.99 level, over 3 hours).

One clock is one replay run and one transaction: its run row and its forecast
rows go in together, so a reader never sees half a clock. A run's id is made from
the label and the clock, so loading the same files again writes nothing new: a
clock whose run is already there is skipped. `--groups` says whose forecasts go in:
`dev`, the development set of ten (the default: the agent covers only those), or
`dev,rest` for all 50. A clock whose files for those groups are not all written yet
waits for a later load. A run's id doesn't depend on the groups, so loading more
groups after a `dev` load needs a new label.

The database has one CPU and the collector writes to it every minute, so each
transaction is small (one clock of the ten: 1,890 rows), has a statement timeout
and a lock timeout, and the loader pauses between clocks.
"""

import argparse
import asyncio
import collections
import datetime
import decimal
import io
import json
import os
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any, Final

import pyarrow
import pyarrow.parquet
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib.agent import tables
from velib.forecast.jobs import backfill
from velib.forecast.model import timestral
from velib.shared import database, logs, raw_files

log = structlog.get_logger()

# The hourly design reads 1 to 3 hours ahead, which is all the files hold.
DEFAULT_MAX_STEP: Final = backfill.STEPS
# Seconds to wait between two clocks, so the collector's writes are never starved.
DEFAULT_PAUSE_S: Final = 2.0
STATEMENT_TIMEOUT: Final = "20s"
LOCK_TIMEOUT: Final = "5s"
MODEL_NAME: Final = "Timestral-209M"
# The levels kept for each target: every knot, for all three.
KEPT_LEVELS: Final[Mapping[timestral.Target, tuple[decimal.Decimal, ...]]] = dict.fromkeys(
    timestral.Target, tables.KNOTS
)
# The groups of files a clock can have: the development set, and the other stations.
GROUPS: Final = frozenset({"dev", "rest"})
# What the command loads unless told otherwise: the agent covers the development set only.
DEFAULT_GROUPS: Final = frozenset({"dev"})
# Fixed, so a run's id depends only on the label and the clock.
_RUN_ID_NAMESPACE: Final = uuid.UUID("6f0f0c2e-3c1a-4a43-9d39-5b8f6f2b7a11")

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def run_id(label: str, as_of: datetime.datetime) -> uuid.UUID:
    """The replay run's id for one clock: the same every time the same clock is loaded."""
    return uuid.uuid5(_RUN_ID_NAMESPACE, f"{label}|{as_of.astimezone(datetime.UTC).isoformat()}")


def per_station_clock(max_step: int = DEFAULT_MAX_STEP) -> int:
    """How many `forecasts` rows one station adds at one clock."""
    return max_step * sum(len(levels) for levels in KEPT_LEVELS.values())


def expected_rows(clocks: int, stations: int, max_step: int = DEFAULT_MAX_STEP) -> int:
    """How many `forecasts` rows `clocks` whole clocks of `stations` stations add."""
    return clocks * stations * per_station_clock(max_step)


def group_clocks(names: Sequence[str]) -> tuple[dict[datetime.datetime, dict[str, str]], int]:
    """The forecast files' names grouped by clock, oldest first: clock -> group -> name.

    Also returns how many names under `runs/` are not a forecast file's name; they
    are left out, so a stray object never stops a load.
    """
    clocks: dict[datetime.datetime, dict[str, str]] = collections.defaultdict(dict)
    strays = 0
    for name in names:
        stamp, _, group = name.rsplit("/", 1)[-1].removesuffix(".parquet").partition("_")
        try:
            clock = datetime.datetime.strptime(stamp, "%Y%m%dT%H%MZ").replace(tzinfo=datetime.UTC)
        except ValueError:
            clock = None
        if clock is None or not name.endswith(".parquet") or group not in GROUPS:
            strays += 1
            continue
        clocks[clock][group] = name
    return dict(sorted(clocks.items())), strays


def timing_name(name: str) -> str:
    """The timing object written with the forecast file `name`."""
    return name.replace(backfill.RUNS, backfill.TIMINGS, 1).replace(".parquet", ".json")


def clock_rows(
    run: uuid.UUID,
    as_of: datetime.datetime,
    table: pyarrow.Table,
    stations: Sequence[int],
    max_step: int,
) -> list[dict[str, Any]]:
    """The `forecasts` rows of one clock: steps 1 to `max_step`, the kept levels only.

    Raises:
        ValueError: The files do not hold each station, target, step and knot
            exactly once, or hold another clock.
    """
    whole = len(stations) * len(KEPT_LEVELS) * backfill.STEPS * len(tables.KNOTS)
    if (
        sorted(set(table.column("station_id").to_pylist())) != sorted(stations)
        or len(table) != whole
    ):
        raise ValueError(f"the files of {as_of.isoformat()} do not hold each station once")
    if set(table.column("as_of").to_pylist()) != {as_of}:
        raise ValueError(f"the files of {as_of.isoformat()} hold another clock")
    knot = {float(value): value for value in tables.KNOTS}
    rows = []
    for row in table.to_pylist():
        target = timestral.Target(row["target"])
        level = knot.get(row["level"])
        if level is None:
            raise ValueError(f"the files of {as_of.isoformat()} hold level {row['level']}")
        if row["step"] > max_step or level not in KEPT_LEVELS[target]:
            continue
        rows.append(
            {
                "forecast_run_id": run,
                "source": tables.Source.TIMESTRAL,
                "as_of": as_of,
                "run_kind": tables.RunKind.REPLAY,
                "station_id": row["station_id"],
                "target": target.value,
                "target_ts": row["target_ts"],
                "hours_ahead": row["step"],
                "level": level,
                "value": row["value"],
            }
        )
    if len(rows) != len(stations) * per_station_clock(max_step):
        raise ValueError(f"the files of {as_of.isoformat()} do not hold each kept row once")
    return rows


def run_row(
    run: uuid.UUID,
    as_of: datetime.datetime,
    label: str,
    manifest: Mapping[str, Any],
    timings: Sequence[Mapping[str, Any]],
    max_step: int,
    groups: frozenset[str],
    stations: int,
) -> dict[str, Any]:
    """The `forecast_runs` row of one clock. Its wall-clock times are those of the model calls."""
    ends = [datetime.datetime.fromisoformat(timing["finished_at"]) for timing in timings]
    starts = [
        end - datetime.timedelta(seconds=timing["read_s"] + timing["forecast_s"])
        for end, timing in zip(ends, timings, strict=True)
    ]
    return {
        "forecast_run_id": run,
        "source": tables.Source.TIMESTRAL,
        "model": MODEL_NAME,
        "settings": {
            "model_repo": manifest["model_repo"],
            "model_revision": manifest["model_revision"],
            "levels": {
                target.value: [str(level) for level in levels]
                for target, levels in KEPT_LEVELS.items()
            },
            "symmetric_averaging": manifest["symmetric_averaging"],
            "covariate_groups": manifest["covariate_groups"],
            "stations": stations,
            "groups": sorted(groups),
            "backfill_commit": manifest["repo_commit"],
            "hours_ahead_loaded": max_step,
            # How many hours Timestral was asked for; the first `max_step` were kept.
            "asked_steps": manifest["asked_steps"],
        },
        "as_of": as_of,
        "run_kind": tables.RunKind.REPLAY,
        "label": label,
        "started_at": min(starts),
        "finished_at": max(ends),
        "status": tables.ForecastRunStatus.OK,
    }


async def _read_table(store: raw_files.ObjectStore, names: Sequence[str]) -> pyarrow.Table:
    """One table from the parquet files `names`."""
    blobs = [await store.read(name) for name in names]
    return await asyncio.to_thread(
        lambda: pyarrow.concat_tables(pyarrow.parquet.read_table(io.BytesIO(b)) for b in blobs)
    )


async def load(
    session_factory: SessionFactory,
    store: raw_files.ObjectStore,
    label: str,
    *,
    prefix: str = "",
    groups: frozenset[str] = DEFAULT_GROUPS,
    max_step: int = DEFAULT_MAX_STEP,
    pause: Callable[[], Coroutine[Any, Any, None]] = lambda: asyncio.sleep(DEFAULT_PAUSE_S),
) -> dict[str, int]:
    """Load every clock under `prefix` whose `groups` files are all there and not loaded yet.

    Returns counts. Files of other groups are left alone.
    """
    if not 1 <= max_step <= backfill.STEPS:
        raise ValueError(f"max_step must be 1 to {backfill.STEPS}")
    if not groups or not groups <= GROUPS:
        raise ValueError(f"groups must be some of {sorted(GROUPS)}")
    manifest = json.loads(await store.read(prefix + backfill.MANIFEST))
    split = manifest["development_set"]
    by_group = {"dev": manifest["stations"][:split], "rest": manifest["stations"][split:]}
    stations = [station for group in sorted(groups) for station in by_group[group]]
    async with session_factory() as session:
        loaded = set(
            await session.scalars(
                sqlalchemy.select(tables.ForecastRun.forecast_run_id).where(
                    tables.ForecastRun.label == label
                )
            )
        )
    counts = {"loaded": 0, "already_there": 0, "not_whole_yet": 0, "refused": 0, "rows": 0}
    clocks, strays = group_clocks(await store.list_names(prefix + backfill.RUNS))
    timed = set(await store.list_names(prefix + backfill.TIMINGS))
    if strays:
        log.warning("stray_objects_left_out", count=strays)
    for as_of, files in clocks.items():
        run = run_id(label, as_of)
        if run in loaded:
            counts["already_there"] += 1
            continue
        names = [files[group] for group in sorted(groups) if group in files]
        if not groups <= set(files) or not {timing_name(name) for name in names} <= timed:
            counts["not_whole_yet"] += 1
            continue
        try:
            table = await _read_table(store, names)
            rows = await asyncio.to_thread(clock_rows, run, as_of, table, stations, max_step)
            timings = [json.loads(await store.read(timing_name(name))) for name in names]
            run_values = run_row(
                run, as_of, label, manifest, timings, max_step, groups, len(stations)
            )
        except (ValueError, KeyError, TypeError) as error:
            # One bad clock is logged and counted, and never stops the later ones.
            counts["refused"] += 1
            log.exception("clock_refused", as_of=as_of.isoformat(), reason=str(error))
            continue
        async with session_factory.begin() as session:
            # Both limits last until this clock's transaction ends.
            await session.execute(
                sqlalchemy.select(
                    sqlalchemy.func.set_config("statement_timeout", STATEMENT_TIMEOUT, True),
                    sqlalchemy.func.set_config("lock_timeout", LOCK_TIMEOUT, True),
                )
            )
            await database.upsert(
                session,
                tables.ForecastRun,
                [run_values],
            )
            await database.upsert(session, tables.Forecast, rows)
        counts["loaded"] += 1
        counts["rows"] += len(rows)
        log.info("clock_loaded", as_of=as_of.isoformat(), rows=len(rows))
        await pause()
    return counts


async def _main(arguments: argparse.Namespace) -> int:
    """Load the files the command line names."""
    url = os.environ.get(arguments.database_url_env, "")
    if not url:
        log.error("no_database_url", variable=arguments.database_url_env)
        return 2
    engine = database.make_engine(url)
    store, prefix = backfill.open_store(arguments.files)
    pause_s = arguments.pause

    async def pause() -> None:
        await asyncio.sleep(pause_s)

    try:
        counts = await load(
            database.make_session_factory(engine),
            store,
            arguments.label,
            prefix=prefix,
            groups=frozenset(arguments.groups.split(",")),
            max_step=arguments.max_step,
            pause=pause,
        )
    finally:
        await engine.dispose()
    log.info("load_finished", **counts)
    return 1 if counts["refused"] else 0


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--database-url-env",
        default="DATABASE_URL",
        help="the environment variable holding the URL of the database to write (never printed)",
    )
    parser.add_argument("--files", required=True, help="gs://bucket/prefix or a local folder")
    parser.add_argument("--label", required=True)
    parser.add_argument(
        "--groups",
        default=",".join(sorted(DEFAULT_GROUPS)),
        help="which stations to load: dev (the development set), rest, or dev,rest",
    )
    parser.add_argument("--max-step", type=int, default=DEFAULT_MAX_STEP)
    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE_S)
    arguments = parser.parse_args(argv)
    if not frozenset(arguments.groups.split(",")) <= GROUPS:
        parser.error(f"--groups must be some of {','.join(sorted(GROUPS))}")
    if not 1 <= arguments.max_step <= backfill.STEPS:
        parser.error(f"--max-step must be 1 to {backfill.STEPS}")
    logs.configure_logging("INFO")
    return asyncio.run(_main(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
