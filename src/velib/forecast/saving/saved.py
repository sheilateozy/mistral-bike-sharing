"""Which hours have no Timestral forecast saved yet, so only those are forecast.

`scripts/runs/dev_day.sh` runs it on the cluster before a development day's agent runs, and
`hourly --replay` asks the same before it loads the model. A saved forecast counts
whoever made it: the live job, an earlier development run or the back-fill, as the agent
reads any of them (`velib.agent.job.gather_facts.this_hour.forecast_run`).

Usage, with the database's URL in DATABASE_URL:
    python -m velib.forecast.saving.saved --clock 2026-12-07T19:00Z --last-clock 2026-12-08T22:00Z

It prints `missing CLOCK` for each hour with none, then `checked N hours`.
"""

import argparse
import asyncio
import datetime
import os
import sys
from collections.abc import Sequence

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent import tables
from velib.shared import database

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def hours_between(first: datetime.datetime, last: datetime.datetime) -> list[datetime.datetime]:
    """Every whole hour from `first` to `last`, both included, oldest first."""
    hour = datetime.timedelta(hours=1)
    return [first + step * hour for step in range((last - first) // hour + 1)]


async def missing_hours(
    session_factory: SessionFactory, clocks: Sequence[datetime.datetime]
) -> list[datetime.datetime]:
    """Those of `clocks` with no finished Timestral run, in the order given."""
    run = tables.ForecastRun
    async with session_factory() as session:
        there = set(
            await session.scalars(
                sqlalchemy.select(run.as_of).where(
                    run.as_of.in_(clocks),
                    run.source == tables.Source.TIMESTRAL,
                    run.status == tables.ForecastRunStatus.OK,
                )
            )
        )
    return [clock for clock in clocks if clock not in there]


async def _main(first: datetime.datetime, last: datetime.datetime) -> None:
    """Print the hours with no forecast."""
    clocks = hours_between(first, last)
    engine = database.make_engine(os.environ["DATABASE_URL"])
    try:
        missing = await missing_hours(database.make_session_factory(engine), clocks)
    finally:
        await engine.dispose()
    for clock in missing:
        sys.stdout.write(f"missing {clock:%Y-%m-%dT%H:%MZ}\n")
    sys.stdout.write(f"checked {len(clocks)} hours\n")


def main() -> None:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--clock", type=datetime.datetime.fromisoformat, required=True)
    parser.add_argument("--last-clock", type=datetime.datetime.fromisoformat, required=True)
    arguments = parser.parse_args()
    asyncio.run(
        _main(
            arguments.clock.astimezone(datetime.UTC), arguments.last_clock.astimezone(datetime.UTC)
        )
    )


if __name__ == "__main__":
    main()
