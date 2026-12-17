"""Command: run past days at the same time, each in order. `python -m velib.evals.days --label PREFIX DAY [DAY ...]`.

Each Paris day is a replay set of its own, PREFIX-DAY. Its 24 hours run one after the
other, so each run reads the notes of the hours before it; nothing carries over from the
day before. As soon as a day's last hour is done, its runs are judged and its score rows
written, whatever the other days are doing.

One process runs them all, on one query runner: the login of the agent's own queries may
hold only 5 connections, and the runner's cap on queries at once keeps all the days
together under it, and the database free for the collector.

Run again with the same label, it carries on: an hour that finished keeps its answers, and
a run that has its judges' rows isn't judged again. A day whose job breaks stops there,
unscored; the others go on, and the command exits 1.

It spends API credit: Mistral and Exa for the runs, Claude for the judges.
"""

import argparse
import asyncio
import datetime
import sys
from collections.abc import Sequence
from typing import Final

import sqlalchemy

from velib.agent import tables
from velib.agent.job.__main__ import Opened, open_tools
from velib.agent.job.run import RunSet, Sessions, log_failure, run_hour
from velib.evals.judges import run as judges
from velib.evals.judges.claude import make_asker
from velib.evals.moves.score import HOUR, day_hour_ends
from velib.evals.saving import write
from velib.shared.logs import configure_logging

# Days judged at once. Each judges 3 runs at a time, so this keeps the calls to Claude near
# its rate limit, not far over it, when the days end together.
DAYS_JUDGED_AT_ONCE: Final = 3


def _now() -> datetime.datetime:
    """The wall clock, in UTC."""
    return datetime.datetime.now(datetime.UTC)


async def run_days(days: Sequence[datetime.date], prefix: str, opened: Opened) -> list[str]:
    """Run, judge and score each of `days` on its own label; give the labels that broke."""
    judging = asyncio.Semaphore(DAYS_JUDGED_AT_ONCE)
    labels = [f"{prefix}-{day.isoformat()}" for day in days]
    ended = await asyncio.gather(
        *(_run_day(day, label, opened, judging) for day, label in zip(days, labels, strict=True))
    )
    return [label for label, whole in zip(labels, ended, strict=True) if not whole]


async def _run_day(
    day: datetime.date, label: str, opened: Opened, judging: asyncio.Semaphore
) -> bool:
    """One day: its hours in order, then its judges and scores. False, logged, if it broke."""
    run_set = RunSet(tables.RunKind.REPLAY, label)
    try:
        done = await _finished(opened.sessions, label)
        for end in day_hour_ends(day):
            if end - HOUR not in done:
                await run_hour(
                    end - HOUR,
                    stations=opened.stations,
                    sessions=opened.sessions,
                    tools=opened.tools,
                    run_set=run_set,
                    now=_now,
                    wait=False,
                )
        # Judged first, so a day with a score is a whole one.
        async with judging:
            await judges.judge_set(
                opened.sessions, make_asker, run_kind=run_set.run_kind, label=label
            )
            # Here too: scoring reads a lot, and the other days' hours need the connections.
            await write.write_scores(opened.sessions, run_set, opened.stations)
    except Exception as error:  # noqa: BLE001 - one day's failure must not stop the others; its text can hold the database's address
        log_failure("day_failed", error, label=label)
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
