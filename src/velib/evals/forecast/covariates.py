"""What do the covariates add? Timestral's saved forecasts against the same ones made without them.

    DATABASE_URL=... python -m velib.evals.forecast.covariates --saved hourly-20nov \\
        --without DIR --first-day 2026-11-20 --last-day 2026-12-11 \\
        --out frontend/src/design/covariates.json

Both sides are scored on the same stations, clocks and hours, with the forecast eval's own
rules for what counts (`accuracy.station_cases`). Two things are compared:

- **Accuracy:** the average miss, the middle forecast against the real number.
- **Confidence:** how often the real number lands inside the 90%, 50% and 10% ranges (a
  range that knows how sure it can be is right that often), and how wide the 90% range is.

`without_covariates.py` makes the files in DIR. The difference in the average miss comes
with a 95% range from resampling whole days.
"""

import argparse
import asyncio
import datetime
import decimal
import itertools
import json
import os
import pathlib
import statistics
from collections.abc import Collection, Sequence
from typing import Any, Final

import pyarrow.parquet
import sqlalchemy
import structlog

from velib.agent import tables
from velib.agent.job.choose_stations import riders_turned_away
from velib.agent.job.gather_facts import this_hour
from velib.agent.job.setup.settings import development_stations
from velib.evals import confidence_range
from velib.evals.forecast import accuracy
from velib.evals.forecast.without_covariates import path_of
from velib.forecast.jobs import backfill
from velib.shared import database, logs

log = structlog.get_logger()

SERIES: Final = ("bikes", "pickups", "returns")
# Each range by its name, with its two ends.
RANGES: Final = {
    "90%": (decimal.Decimal("0.05"), decimal.Decimal("0.95")),
    "50%": (decimal.Decimal("0.25"), decimal.Decimal("0.75")),
    "10%": (decimal.Decimal("0.45"), decimal.Decimal("0.55")),
}

# The same forecast hour with the covariates and without them.
type Pair = tuple[accuracy.Miss, accuracy.Miss]


def file_levels(path: pathlib.Path) -> this_hour.RunLevels:
    """One file's forecasts, in the shape the saved ones are read in."""
    found: this_hour.RunLevels = {}
    for row in pyarrow.parquet.read_table(path).to_pylist():
        steps = found.setdefault(row["station_id"], {}).setdefault(
            row["target"], [{} for _ in range(riders_turned_away.STEPS)]
        )
        steps[row["step"] - 1][decimal.Decimal(f"{row['level']:.2f}")] = row["value"]
    return found


def paired(with_them: Sequence[accuracy.Miss], without: Sequence[accuracy.Miss]) -> list[Pair]:
    """The two sides' cases matched; raises if one side has a case the other lacks."""
    key = lambda miss: (miss.station_id, miss.clock, miss.step, miss.series)
    other = {key(miss): miss for miss in without}
    if len(with_them) != len(other) or any(key(miss) not in other for miss in with_them):
        raise ValueError("the two sides don't hold the same cases")
    return [(miss, other[key(miss)]) for miss in with_them]


def compare(pairs: Sequence[Pair]) -> dict[str, dict[str, Any]]:
    """Each series' accuracy and confidence on both sides, all 3 hours ahead together."""
    found = {}
    for series in SERIES:
        cases = sorted((p for p in pairs if p[0].series == series), key=lambda p: p[0].day)
        days = [list(group) for _, group in itertools.groupby(cases, key=lambda p: p[0].day)]
        found[series] = {
            "cases": len(cases),
            "days": len(days),
            "with": _side([pair[0] for pair in cases]),
            "without": _side([pair[1] for pair in cases]),
            "extra_miss_without": _extra(days),
            "extra_miss_range": confidence_range.resampled_range(days, _extra),
            "days_better_with": sum((_extra([day]) or 0) > 0 for day in days),
        }
    return found


def _extra(days: Sequence[Sequence[Pair]]) -> float | None:
    """How much larger the average miss is without covariates; None with no case."""
    cases = [pair for day in days for pair in day]
    if not cases:
        return None
    return statistics.fmean(without.timestral - with_.timestral for with_, without in cases)


def _side(misses: Sequence[accuracy.Miss]) -> dict[str, Any] | None:
    """One side's average miss, the share of real numbers inside each range, and its 90% width."""
    if not misses:
        return None
    low, high = RANGES["90%"]
    return {
        "average_miss": statistics.fmean(miss.timestral for miss in misses),
        "inside": {
            name: statistics.fmean(miss.levels[a] <= miss.real <= miss.levels[b] for miss in misses)
            for name, (a, b) in RANGES.items()
        },
        "width_90": statistics.fmean(miss.levels[high] - miss.levels[low] for miss in misses),
    }


async def read_pairs(
    session_factory: backfill.SessionFactory,
    *,
    saved: str,
    folder: pathlib.Path,
    clocks: Collection[datetime.datetime],
    stations: Sequence[int],
) -> list[Pair]:
    """Both sides' cases at every clock that has a forecast saved under `saved` and a file."""
    pairs: list[Pair] = []
    runs = tables.ForecastRun
    async with session_factory() as session:
        made = await session.execute(
            sqlalchemy.select(runs.as_of, runs.forecast_run_id).where(
                runs.label == saved,
                runs.source == tables.Source.TIMESTRAL,
                runs.status == tables.ForecastRunStatus.OK,
                runs.as_of.in_(clocks),
            )
        )
        for clock, run_id in sorted(made.tuples()):
            path = path_of(folder, clock)
            if not path.exists():
                continue
            with_them = await this_hour.forecast_levels(session, run_id, stations)
            without = await asyncio.to_thread(file_levels, path)
            pairs += paired(
                await accuracy.misses_at(session, clock, stations, with_them),
                await accuracy.misses_at(session, clock, stations, without),
            )
    return pairs


async def _main(arguments: argparse.Namespace) -> None:
    """Compare the two sides on the days asked for, and save the figures."""
    engine = backfill.read_only_engine(os.environ["DATABASE_URL"])
    try:
        pairs = await read_pairs(
            database.make_session_factory(engine),
            saved=arguments.saved,
            folder=arguments.without,
            clocks=accuracy.day_clocks(arguments.first_day, arguments.last_day),
            stations=development_stations(),
        )
    finally:
        await engine.dispose()
    clocks = {with_.clock for with_, _ in pairs}
    found = {"clocks": len(clocks), "series": await asyncio.to_thread(compare, pairs)}
    await asyncio.to_thread(arguments.out.write_text, json.dumps(found, indent=2))
    log.info("covariates_compared", clocks=len(clocks), out=str(arguments.out))


def main(argv: Sequence[str] | None = None) -> None:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    day = datetime.date.fromisoformat
    parser.add_argument("--saved", required=True, help="the label of the saved forecasts")
    parser.add_argument("--without", required=True, type=pathlib.Path, help="the files' folder")
    parser.add_argument("--first-day", required=True, type=day, help="a Paris day")
    parser.add_argument("--last-day", required=True, type=day, help="a Paris day")
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the JSON file to write")
    arguments = parser.parse_args(argv)
    logs.configure_logging("INFO")
    asyncio.run(_main(arguments))


if __name__ == "__main__":
    main()
