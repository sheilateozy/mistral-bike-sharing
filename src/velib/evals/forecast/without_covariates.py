"""Make Timestral's forecasts again with chosen covariate groups, none by default: one file a clock.

    DATABASE_URL=... python -m velib.evals.forecast.without_covariates --out DIR \\
        --first 2026-11-19T23:00Z --last 2026-12-11T19:00Z

The saved forecasts were made with every covariate group. This makes the same forecasts,
at the same clocks and for the same stations, with none of them: Timestral then sees only
each series' own past. Everything else is the back-fill's own path: the inputs as of the
clock, 24 hours asked and the first 3 kept, every level. `--groups` names groups to keep,
so one group can be tested alone, and `--groups all` makes the saved forecasts again, to
check that the two sides differ only in the covariates.

The database is only read. A clock already saved is skipped, so a stopped run carries on.
`covariates.py` scores the files against the saved forecasts.
"""

import argparse
import asyncio
import datetime
import os
import pathlib
import time
from collections.abc import Collection, Sequence
from typing import Final

import pyarrow.parquet
import structlog

from velib.evals.riders_saved import score_days
from velib.forecast.jobs import backfill
from velib.forecast.model import timestral, timestral_inputs
from velib.forecast.model.timestral_inputs import CovariateGroup
from velib.shared import database, logs

log = structlog.get_logger()

# The first clock of the held-out week: midnight in Paris on its first day.
HELD_OUT_FROM: Final = datetime.datetime.combine(
    score_days.HELD_OUT[0], datetime.time(), score_days.PARIS
).astimezone(datetime.UTC)


def path_of(out: pathlib.Path, clock: datetime.datetime) -> pathlib.Path:
    """The file one clock's forecasts are saved in."""
    return out / f"{clock.astimezone(datetime.UTC):%Y%m%dT%H%MZ}.parquet"


async def make(
    session_factory: backfill.SessionFactory,
    model: timestral.QuantileModel,
    clocks: Sequence[datetime.datetime],
    stations: Sequence[int],
    groups: Collection[CovariateGroup],
    out: pathlib.Path,
) -> int:
    """Forecast every clock that has no file yet, oldest first; gives how many were made."""
    made = 0
    for clock in clocks:
        path = path_of(out, clock)
        if path.exists():
            continue
        started = time.perf_counter()
        async with session_factory() as session:
            built = await timestral_inputs.build_inputs(
                session, stations, clock, horizon_hours=backfill.ASKED_STEPS
            )
        result = await asyncio.to_thread(
            timestral.forecast,
            model,
            built,
            groups,
            levels=backfill.KNOTS,
            targets=backfill.TARGETS,
        )
        table = backfill.forecast_table(backfill.first_steps(result), backfill.KNOTS)
        await asyncio.to_thread(_save, table, path)
        made += 1
        log.info(
            "forecast_made",
            clock=clock.isoformat(),
            seconds=round(time.perf_counter() - started, 1),
        )
    return made


def _save(table: pyarrow.Table, path: pathlib.Path) -> None:
    """Write the file whole: under another name first, so a stopped run leaves no half file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    pyarrow.parquet.write_table(table, partial, compression="zstd")
    partial.replace(path)


def _groups(text: str) -> frozenset[CovariateGroup]:
    """`none`, `all`, or group names joined by commas."""
    if text == "none":
        return frozenset()
    if text == "all":
        return frozenset(CovariateGroup)
    return frozenset(CovariateGroup(name) for name in text.split(","))


async def _main(arguments: argparse.Namespace) -> int:
    """Make the forecasts the command line asks for."""
    if arguments.last >= HELD_OUT_FROM:
        log.error("held_out", last=arguments.last.isoformat())
        return 2
    jobs = backfill.plan_jobs(
        backfill.day_stations()[: backfill.DEVELOPMENT_SET], arguments.first, arguments.last
    )
    clocks = [job.as_of for job in jobs][: arguments.limit]
    engine = backfill.read_only_engine(os.environ["DATABASE_URL"])
    try:
        model = await asyncio.to_thread(timestral.load_model)
        made = await make(
            database.make_session_factory(engine),
            model,
            clocks,
            jobs[0].station_ids,
            arguments.groups,
            arguments.out,
        )
    finally:
        await engine.dispose()
    log.info("forecasts_finished", made=made, clocks=len(clocks))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the folder for the files")
    parser.add_argument("--first", required=True, type=backfill.clock_argument, help="UTC")
    parser.add_argument("--last", required=True, type=backfill.clock_argument, help="UTC")
    parser.add_argument("--groups", type=_groups, default=frozenset(), help="none, all, or names")
    parser.add_argument("--limit", type=int, help="only the first N clocks")
    arguments = parser.parse_args(argv)
    logs.configure_logging("INFO")
    return asyncio.run(_main(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
