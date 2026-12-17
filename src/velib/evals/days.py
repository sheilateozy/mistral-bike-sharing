"""Command: run past days, many hours at the same time. `python -m velib.evals.days --label PREFIX DAY [DAY ...]`.

Each Paris day is a replay set of its own, PREFIX-DAY. No run is shown what another one
answered, so the hours of all the days run side by side, with at most `RUNS_AT_ONCE` agent
runs going. As soon as a day's last hour is done, its runs are judged and its score rows written, whatever the
other days are doing.

One process runs them all, on one query runner: the login of the agent's own queries may
hold only 5 connections, and the runner's cap on queries at once keeps all the days
together under it, and the database free for the collector.

Run again with the same label, it carries on: an hour that finished keeps its answers, and
a run that has its judges' rows isn't judged again. When an hour breaks, its day stops
there, unscored; the other days go on, and the command exits 1.

It spends API credit: Mistral and Exa for the runs, Claude for the judges.
"""

import argparse
import asyncio
import dataclasses
import datetime
import sys
from collections.abc import Sequence
from typing import Final

import sqlalchemy

from velib.agent import tables
from velib.agent.job.__main__ import Opened, open_tools
from velib.agent.job.run_hour import RunSet, Sessions, log_failure, run_hour
from velib.evals.judges import run_judges as judges
from velib.evals.judges.ask_claude import make_asker
from velib.evals.riders_saved.score_days import HOUR, day_hour_ends
from velib.evals.saving import score_writer
from velib.shared.logs import configure_logging

# Runs at once, over all the hours: the most that Mistral has been seen to answer without
# refusing one (on 17 December 2026).
RUNS_AT_ONCE: Final = 24
# Hours at once. An hour has about 1.4 runs, so this keeps the runs' turns full.
HOURS_AT_ONCE: Final = 24
# Days judged at once. Each judges 3 runs at a time, so this keeps the calls to Claude near
# its rate limit, not far over it, when the days end together.
DAYS_JUDGED_AT_ONCE: Final = 3


def _now() -> datetime.datetime:
    """The wall clock, in UTC."""
    return datetime.datetime.now(datetime.UTC)


async def run_days(days: Sequence[datetime.date], prefix: str, opened: Opened) -> list[str]:
    """Run, judge and score each of `days` on its own label; give the labels that broke."""
    running, judging = asyncio.Semaphore(HOURS_AT_ONCE), asyncio.Semaphore(DAYS_JUDGED_AT_ONCE)
    tools = dataclasses.replace(opened.tools, turn=asyncio.Semaphore(RUNS_AT_ONCE))
    opened = dataclasses.replace(opened, tools=tools)
    labels = [f"{prefix}-{day.isoformat()}" for day in days]
    ended = await asyncio.gather(
        *(
            _run_day(day, label, opened, running, judging)
            for day, label in zip(days, labels, strict=True)
        )
    )
    return [label for label, whole in zip(labels, ended, strict=True) if not whole]


async def _run_day(
    day: datetime.date,
    label: str,
    opened: Opened,
    running: asyncio.Semaphore,
    judging: asyncio.Semaphore,
) -> bool:
    """One day: its hours, then its judges and scores. False, logged, if it broke."""
    run_set = RunSet(tables.RunKind.REPLAY, label)

    async def hour(clock: datetime.datetime) -> None:
        async with running:
            await run_hour(
                clock,
                stations=opened.stations,
                sessions=opened.sessions,
                tools=opened.tools,
                run_set=run_set,
                now=_now,
                wait=False,
            )

    try:
        done = await _finished(opened.sessions, label)
        # An hour that breaks stops the day's others: the day can't be scored without it.
        async with asyncio.TaskGroup() as group:
            for clock in (end - HOUR for end in day_hour_ends(day)):
                if clock not in done:
                    group.create_task(hour(clock))
        # Judged first, so a day with a score is a whole one.
        async with judging:
            await judges.judge_set(
                opened.sessions, make_asker, run_kind=run_set.run_kind, label=label
            )
            # Here too: scoring reads a lot, and the other days' hours need the connections.
            await score_writer.write_scores(opened.sessions, run_set, opened.stations)
    except Exception as error:  # noqa: BLE001 - one day's failure must not stop the others; its text can hold the database's address
        # A task group wraps what broke an hour; the first is what to look at.
        cause = error.exceptions[0] if isinstance(error, ExceptionGroup) else error
        log_failure("day_failed", cause, label=label)
        return False
    return True


async def _finished(sessions: Sessions, label: str) -> set[datetime.datetime]:
    """The clocks of `label` whose hour finished. A failed run in one stays failed, as live."""
    hours = tables.AgentHour
    async with sessions() as session:
        found = await session.scalars(
            sqlalchemy.select(hours.clock).where(
                hours.run_kind == tables.RunKind.REPLAY,
                hours.label == label,
                hours.status == tables.HourStatus.OK,
            )
        )
        return set(found)


async def _main(days: Sequence[datetime.date], prefix: str) -> int:
    """Open the real tools and run the days. Each search stops at its own hour's clock."""
    try:
        async with open_tools(lambda clock: clock, live=False) as opened:
            broken = await run_days(days, prefix, opened)
    except Exception as error:  # noqa: BLE001 - logged without its text, which can hold the database's address
        log_failure("days_failed", error)
        return 1
    return 1 if broken else 0


def main() -> None:
    """Parse the arguments and run the days."""
    parser = argparse.ArgumentParser(description="Run past days at the same time.")
    parser.add_argument("days", nargs="+", type=datetime.date.fromisoformat, metavar="DAY")
    parser.add_argument("--label", required=True, help="each day's set is LABEL-DAY")
    arguments = parser.parse_args()
    configure_logging("INFO")
    sys.exit(asyncio.run(_main(arguments.days, arguments.label)))


if __name__ == "__main__":
    main()
