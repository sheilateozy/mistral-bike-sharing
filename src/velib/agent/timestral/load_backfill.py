"""Loads the hourly back-fill's forecast files into `agent.forecast_runs` and `agent.forecasts`.

    uv run python -m velib.agent.timestral.load_backfill --database-url-file FILE \\
        --files DIR --label LABEL [--max-step 6] [--pause 2]

One clock is one replay run and one transaction: its run row and its forecast
rows go in together, so a reader never sees half a clock. A run's id is made from
the label and the clock, so loading the same files again writes nothing new: a
clock whose run is already there is skipped, and a run that went in half-way
(it cannot, being one transaction) would be overwritten with the same numbers.

The database has one CPU and the collector writes to it every minute, so each
transaction is small (one clock: a few thousand rows), has a statement timeout
and a lock timeout, and the loader pauses between clocks.
"""

import argparse
import asyncio
import collections
import datetime
import json
import pathlib
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any, Final

import pyarrow
import pyarrow.compute
import pyarrow.parquet
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib import db, logs
from velib.agent import tables
from velib.agent.timestral import backfill

log = structlog.get_logger()

# The hourly design reads up to 6 hours ahead; the files keep all 24.
DEFAULT_MAX_STEP: Final = 6
# Seconds to wait between two clocks, so the collector's writes are never starved.
DEFAULT_PAUSE_S: Final = 2.0
STATEMENT_TIMEOUT: Final = "20s"
LOCK_TIMEOUT: Final = "5s"
MODEL_NAME: Final = "Timestral-209M"
# Fixed, so a run's id depends only on the label and the clock.
_RUN_ID_NAMESPACE: Final = uuid.UUID("6f0f0c2e-3c1a-4a43-9d39-5b8f6f2b7a11")

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def run_id(label: str, as_of: datetime.datetime) -> uuid.UUID:
    """The replay run's id for one clock: the same every time the same clock is loaded."""
    return uuid.uuid5(_RUN_ID_NAMESPACE, f"{label}|{as_of.astimezone(datetime.UTC).isoformat()}")


def read_clocks(files: pathlib.Path) -> dict[datetime.datetime, list[pathlib.Path]]:
    """The forecast files under `files`, grouped by the clock in their name, oldest first."""
    clocks: dict[datetime.datetime, list[pathlib.Path]] = collections.defaultdict(list)
    for path in sorted(files.glob("runs/*/*.parquet")):
        stamp = path.name.split("_", 1)[0]
        clock = datetime.datetime.strptime(stamp, "%Y%m%dT%H%MZ").replace(tzinfo=datetime.UTC)
        clocks[clock].append(path)
    return dict(sorted(clocks.items()))


def clock_rows(
    run: uuid.UUID,
    as_of: datetime.datetime,
    paths: Sequence[pathlib.Path],
    stations: Sequence[int],
    max_step: int,
) -> list[dict[str, Any]]:
    """The `forecasts` rows of one clock, steps 1 to `max_step`, from its files.

    Raises:
        ValueError: The files do not hold each station once, or hold another clock.
    """
    table = pyarrow.concat_tables(pyarrow.parquet.read_table(path) for path in paths)
    found = sorted(set(table.column("station_id").to_pylist()))
    if found != sorted(stations) or len(table) != len(stations) * 3 * 24 * len(tables.LEVELS):
        raise ValueError(f"the files of {as_of.isoformat()} do not hold each station once")
    if set(table.column("as_of").to_pylist()) != {as_of}:
        raise ValueError(f"the files of {as_of.isoformat()} hold another clock")
    kept = table.filter(pyarrow.compute.field("step") <= max_step)
    level = {float(value): value for value in tables.LEVELS}
    return [
        {
            "forecast_run_id": run,
            "source": tables.Source.TIMESTRAL,
            "as_of": as_of,
            "run_kind": tables.RunKind.REPLAY,
            "station_id": row["station_id"],
            "target": row["target"],
            "target_ts": row["target_ts"],
            "hours_ahead": row["step"],
            "level": level[row["level"]],
            "value": row["value"],
        }
        for row in kept.to_pylist()
    ]


def run_row(
    run: uuid.UUID,
    as_of: datetime.datetime,
    label: str,
    manifest: Mapping[str, Any],
    timings: Sequence[Mapping[str, Any]],
    max_step: int,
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
            "horizon_hours": manifest["horizon_hours"],
            "levels": [str(level) for level in tables.LEVELS],
            "symmetric_averaging": manifest["symmetric_averaging"],
            "covariate_groups": manifest["covariate_groups"],
            "stations": len(manifest["stations"]),
            "backfill_commit": manifest["repo_commit"],
            "hours_ahead_loaded": max_step,
        },
        "as_of": as_of,
        "run_kind": tables.RunKind.REPLAY,
        "label": label,
        "started_at": min(starts),
        "finished_at": max(ends),
        "status": tables.ForecastRunStatus.OK,
    }


async def load(
    session_factory: SessionFactory,
    files: pathlib.Path,
    label: str,
    *,
    max_step: int = DEFAULT_MAX_STEP,
    pause: Callable[[], Coroutine[Any, Any, None]] = lambda: asyncio.sleep(DEFAULT_PAUSE_S),
) -> dict[str, int]:
    """Load every whole clock under `files` that is not loaded yet; returns counts.

    A clock whose files do not hold all the manifest's stations yet (the back-fill
    is still running) is left for a later load.
    """
    manifest = json.loads((files / backfill.MANIFEST).read_text())
    stations = manifest["stations"]
    timings: dict[datetime.datetime, list[dict[str, Any]]] = collections.defaultdict(list)
    for line in (files / backfill.TIMINGS).read_text().splitlines():
        timing = json.loads(line)
        timings[datetime.datetime.fromisoformat(timing["as_of"])].append(timing)
    async with session_factory() as session:
        loaded = set(
            await session.scalars(
                sqlalchemy.select(tables.ForecastRun.forecast_run_id).where(
                    tables.ForecastRun.label == label
                )
            )
        )
    counts = {"loaded": 0, "already_there": 0, "not_whole_yet": 0, "rows": 0}
    for as_of, paths in read_clocks(files).items():
        run = run_id(label, as_of)
        if run in loaded:
            counts["already_there"] += 1
            continue
        groups = {path.name.split("_", 1)[1].removesuffix(".parquet") for path in paths}
        if not (groups == {"all"} or groups == {"dev", "rest"}):
            counts["not_whole_yet"] += 1
            continue
        rows = clock_rows(run, as_of, paths, stations, max_step)
        async with session_factory.begin() as session:
            # Both limits last until this clock's transaction ends.
            await session.execute(
                sqlalchemy.select(
                    sqlalchemy.func.set_config("statement_timeout", STATEMENT_TIMEOUT, True),
                    sqlalchemy.func.set_config("lock_timeout", LOCK_TIMEOUT, True),
                )
            )
            await db.upsert(
                session,
                tables.ForecastRun,
                [run_row(run, as_of, label, manifest, timings[as_of], max_step)],
            )
            await db.upsert(session, tables.Forecast, rows)
        counts["loaded"] += 1
        counts["rows"] += len(rows)
        log.info("clock_loaded", as_of=as_of.isoformat(), rows=len(rows))
        await pause()
    return counts


def expected_rows(clocks: int, stations: int, max_step: int = DEFAULT_MAX_STEP) -> int:
    """How many `forecasts` rows `clocks` whole clocks add: 3 targets and 5 levels per step."""
    return clocks * stations * 3 * max_step * len(tables.LEVELS)


async def _main(arguments: argparse.Namespace) -> int:
    """Load the files the command line names."""
    url = arguments.database_url_file.read_text().strip()
    engine = db.make_engine(url)
    pause_s = arguments.pause

    async def pause() -> None:
        await asyncio.sleep(pause_s)

    try:
        counts = await load(
            db.make_session_factory(engine),
            arguments.files,
            arguments.label,
            max_step=arguments.max_step,
            pause=pause,
        )
    finally:
        await engine.dispose()
    log.info("load_finished", **counts)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--database-url-file",
        type=pathlib.Path,
        required=True,
        help="a file holding the URL of the database to write (it is never printed)",
    )
    parser.add_argument("--files", type=pathlib.Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--max-step", type=int, default=DEFAULT_MAX_STEP)
    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE_S)
    arguments = parser.parse_args(argv)
    if not 1 <= arguments.max_step <= tables.MAX_HOURS_AHEAD:
        parser.error(f"--max-step must be 1 to {tables.MAX_HOURS_AHEAD}")
    logs.configure_logging("INFO")
    return asyncio.run(_main(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
