"""Run an agent on one station's whole day, and count the riders its moves saved.

What every experiment on the agent shares. A case is one station on one Paris day. An
experiment picks its cases before it runs anything, gives each setup of the agent as a
`Tools`, and runs each setup on each case several times, because two runs of one setup
differ too. Each of those passes has a label of its own.
"""

import dataclasses
import datetime
from collections.abc import Callable
from typing import Final

import sqlalchemy
import structlog

from velib.agent import tables
from velib.agent.job.run import RunSet, Sessions, Tools, run_hour
from velib.evals.moves import score

log = structlog.get_logger()

# How many times an hour is run before its failed run is given up on.
TRIES: Final = 3


@dataclasses.dataclass(frozen=True)
class Case:
    """One station's whole Paris day."""

    station_id: int
    day: datetime.date


@dataclasses.dataclass(frozen=True)
class CaseScore:
    """One pass's result on a case: the riders turned away with no move, and by who chose the moves."""

    runs: int
    no_move: float
    turned_away: dict[str, float]

    def saved(self, rung: str) -> float:
        """Riders saved from no move by `rung`'s moves ("code" or "agent")."""
        return self.no_move - self.turned_away[rung]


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


async def run_case(
    sessions: Sessions,
    case: Case,
    *,
    label: str,
    tools: Tools,
    now: Callable[[], datetime.datetime],
) -> float:
    """Run every hour of the case's day in order, as replay `label`; gives what it cost.

    The agent runs in the hours the job would run it. An hour with a failed run is run
    again before the next one starts, since each run reads the notes before it. An hour
    already finished is skipped, so a stopped pass carries on.

    Raises:
        RuntimeError: An hour still has a failed run after `TRIES` tries.
    """
    done = await _finished(sessions, label)
    cost = 0.0
    for end in score.day_hour_ends(case.day):
        clock = end - score.HOUR
        if clock in done:
            continue
        cost += await run_one_hour(
            sessions, clock, case.station_id, label=label, tools=tools, now=now
        )
    return cost


async def run_one_hour(
    sessions: Sessions,
    clock: datetime.datetime,
    station_id: int,
    *,
    label: str,
    tools: Tools,
    now: Callable[[], datetime.datetime],
) -> float:
    """Run one station's one hour as replay `label`, again if it fails; gives what it cost.

    Raises:
        RuntimeError: The run still failed after `TRIES` tries.
    """
    cost = 0.0
    for _ in range(TRIES):
        hour = await run_hour(
            clock,
            stations=[station_id],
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
    """The clocks of `label` that ended well: no hour missed, no run on its fallback."""
    hours, decisions = tables.AgentHour, tables.StationDecision
    fell_back = (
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
                ~fell_back,
            )
        )
        return set(found)


async def score_case(session_factory: score.SessionFactory, case: Case, *, label: str) -> CaseScore:
    """Play the case's whole day with the calculation's moves and with those `label`'s agent made.

    Raises ValueError when a run of the case gave no answer of its own: its saved move
    would be the calculation's, which would blur what is compared. Also when the day
    isn't built, or an hour of it can't be scored.
    """
    decided = await score.station_sources(session_factory, case.station_id, case.day, label=label)
    if not decided or set(decided) != {tables.DecisionSource.AGENT}:
        raise ValueError(f"{label}: not every run of station {case.station_id} gave its own answer")
    found = await score.score_run_set(
        session_factory,
        run_kind=tables.RunKind.REPLAY,
        label=label,
        stations=[case.station_id],
    )
    rows = [
        row
        for row in found.days
        if row["station_id"] == case.station_id
        and row["paris_date"] == case.day.isoformat()
        and row["fill"] == score.MAIN_FILL
    ]
    if len(rows) != 1 or rows[0]["unscored_hours"]:
        raise ValueError(f"{label}: {case.day} at station {case.station_id} can't be scored whole")
    (row,) = rows
    return CaseScore(
        runs=len(decided),
        no_move=row["no_move"],
        turned_away={rung: row[rung] for rung in ("code", "agent")},
    )
