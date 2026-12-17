"""Run an agent on whole days, and count the riders its moves saved.

What the experiments on the agent share. A day is run hour by hour through the hourly
job's own code, under a label of its own, and then replayed against the real riders.
"""

import dataclasses
import datetime
from collections.abc import Callable, Sequence
from typing import Final

import sqlalchemy
import structlog

from velib.agent import tables
from velib.agent.job.run import RunSet, Sessions, Tools, run_hour
from velib.evals.moves import score

log = structlog.get_logger()

# How many times an hour is run before its failed run is given up on.
TRIES: Final = 3
# The estimate of hidden riders halved: how much a result leans on it.
HALF_FILL: Final = "served_rate_x0.5"


@dataclasses.dataclass(frozen=True)
class DayScore:
    """One label's day: its runs, the riders turned away with no move, and the riders saved.

    Both counts add an estimate of hidden riders, those who came while a station was empty or
    full. `saved_at_half` is the riders saved with half that estimate.
    """

    runs: int
    no_move: float
    saved: float
    saved_at_half: float


async def check_throwaway(sessions: Sessions) -> None:
    """Refuse a database that holds live hours: an experiment's runs never sit beside them."""
    async with sessions() as session:
        live = await session.scalar(
            sqlalchemy.select(tables.AgentHour.hour_id)
            .where(tables.AgentHour.run_kind == tables.RunKind.LIVE)
            .limit(1)
        )
    if live is not None:
        raise ValueError("this database holds live hours: run experiments on a copy")


async def run_day(
    sessions: Sessions,
    day: datetime.date,
    stations: Sequence[int],
    *,
    label: str,
    tools: Tools,
    now: Callable[[], datetime.datetime],
) -> float:
    """Run every hour of one Paris day in order, as replay `label`; gives what it cost.

    The agent runs where the job would run it. An hour with a failed run is run again
    before the next one starts, since each run reads the notes before it. An hour already
    finished is skipped, so a stopped day carries on.

    Raises:
        RuntimeError: An hour still has a failed run after `TRIES` tries.
    """
    done = await _finished(sessions, label)
    cost = 0.0
    for end in score.day_hour_ends(day):
        clock = end - score.HOUR
        if clock not in done:
            cost += await run_one_hour(sessions, clock, stations, label=label, tools=tools, now=now)
    return cost


async def run_one_hour(
    sessions: Sessions,
    clock: datetime.datetime,
    stations: Sequence[int],
    *,
    label: str,
    tools: Tools,
    now: Callable[[], datetime.datetime],
) -> float:
    """Run one hour at `stations` as replay `label`, again if a run of it fails; gives what it cost.

    Raises:
        RuntimeError: The run still failed after `TRIES` tries.
    """
    cost = 0.0
    for _ in range(TRIES):
        hour = await run_hour(
            clock,
            stations=stations,
            sessions=sessions,
            tools=tools,
            run_set=RunSet(tables.RunKind.REPLAY, label),
            now=now,
            wait=False,
        )
        cost += hour.cost_usd
        if hour.status == tables.HourStatus.OK and all(
            source == tables.DecisionSource.AGENT for source in hour.runs.values()
        ):
            return cost
        log.warning("experiment_hour_again", label=label, clock=clock.isoformat())
    raise RuntimeError(f"{label}: the run at {clock.isoformat()} kept failing")


async def _finished(sessions: Sessions, label: str) -> set[datetime.datetime]:
    """The clocks of `label` that ended well: no hour missed, no failed run."""
    hours, decisions = tables.AgentHour, tables.StationDecision
    failed = (
        sqlalchemy.select(decisions.hour_id)
        .where(decisions.hour_id == hours.hour_id, decisions.source != tables.DecisionSource.AGENT)
        .exists()
    )
    async with sessions() as session:
        found = await session.scalars(
            sqlalchemy.select(hours.clock).where(
                hours.run_kind == tables.RunKind.REPLAY,
                hours.label == label,
                hours.status == tables.HourStatus.OK,
                ~failed,
            )
        )
        return set(found)


async def score_day(
    sessions: Sessions, day: datetime.date, stations: Sequence[int], *, label: str
) -> DayScore:
    """Play the whole day with the moves `label`'s agent made, and with none, at `stations`.

    Raises ValueError when a run of the day failed: no move is saved for it, which would
    count against the agent. Also when the day isn't built, or an hour of it can't be scored.
    """
    sources = await _sources(sessions, day, label)
    if not sources or set(sources) != {tables.DecisionSource.AGENT}:
        raise ValueError(f"{label}: not every run of {day} gave its own answer")
    found = await score.score_run_set(
        sessions, run_kind=tables.RunKind.REPLAY, label=label, stations=stations
    )
    rows = [row for row in found.days if row["paris_date"] == day.isoformat()]
    main = [row for row in rows if row["fill"] == score.MAIN_FILL]
    if len(main) != len(stations) or any(row["unscored_hours"] for row in main):
        raise ValueError(f"{label}: {day} can't be scored whole")
    return DayScore(
        runs=len(sources),
        no_move=sum(row["no_move"] for row in main),
        saved=sum(row["no_move"] - row["agent"] for row in main),
        saved_at_half=sum(
            row["no_move"] - row["agent"] for row in rows if row["fill"] == HALF_FILL
        ),
    )


async def _sources(sessions: Sessions, day: datetime.date, label: str) -> list[str]:
    """Whether each saved decision of replay `label` on one Paris day is the agent's, or failed."""
    ends = score.day_hour_ends(day)
    decisions, hours = tables.StationDecision, tables.AgentHour
    async with sessions() as session:
        found = await session.scalars(
            sqlalchemy.select(decisions.source)
            .join(hours, hours.hour_id == decisions.hour_id)
            .where(
                hours.run_kind == tables.RunKind.REPLAY,
                hours.label == label,
                decisions.clock >= ends[0] - score.HOUR,
                decisions.clock < ends[-1],
            )
        )
        return list(found)
