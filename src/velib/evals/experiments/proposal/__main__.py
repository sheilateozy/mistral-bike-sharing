"""Run the agent with a proposed move and without one on the same days, and compare the riders saved.

    DATABASE_URL=... LLM_DATABASE_URL=... python -m velib.evals.experiments.proposal \\
        --out frontend/src/design/proposal.json [--score-only]

"with_proposal" is `task.py`, the agent as it ran until 17 December 2026; "choosing_alone"
is the agent as it runs every hour now. Both get the same model, forecast, data, tools and
hours: every hour of 8 and 10 December, at each of the ten stations, one run each. The
databases named must be a copy with no live hours. A stopped run carries on where it was.

In the saved runs a station had one when the calculation found bikes to move there. A new run
uses the hourly job's present rule, so it may cover fewer station hours.

The rule was set before the runs: choosing alone had to save more riders at the main
estimate of hidden riders and at half of it. It won at the main one only, so this doesn't
prove that it is better. The result says so, beside both numbers.
"""

import argparse
import asyncio
import dataclasses
import datetime
import itertools
import json
import pathlib
from collections.abc import Mapping, Sequence
from typing import Any, Final

import sqlalchemy
import structlog

from velib.agent import tables
from velib.agent.job.run_hour import Sessions, Tools
from velib.agent.job.setup.settings import development_stations
from velib.agent.station_agent import llm
from velib.agent.station_agent.station_task import SUBMIT_DECISION, StationTask
from velib.evals.experiments import cases, one_hour
from velib.evals.experiments.cases import DayScore
from velib.evals.experiments.proposal.task import ProposalTask
from velib.shared.logs import configure_logging

log = structlog.get_logger()

DAYS: Final = (datetime.date(2026, 12, 8), datetime.date(2026, 12, 10))
AGENTS: Final = {"with_proposal": ProposalTask, "choosing_alone": StationTask}
MET: Final = (
    "Choosing alone saved more riders at both estimates, as the rule set before the runs asks."
)
NOT_MET: Final = (
    "Choosing alone didn't save more riders at both estimates, as the rule set before the"
    " runs asks, so this isn't proof that it is better."
)


def label_of(agent: str, day: datetime.date) -> str:
    """The replay label of one agent's day."""
    return f"{agent}-{day.isoformat()}"


def summary(scores: Mapping[str, Sequence[DayScore]], kept: int) -> dict[str, Any]:
    """Riders each agent saved over `DAYS`, at the main estimate and at half the hidden riders.

    `kept` is how many of the runs with a proposal kept it. `verdict` says whether the
    result met the rule set before the runs: choosing alone saves more at both estimates.
    """
    anyone = next(iter(scores.values()))
    found: dict[str, Any] = {
        "days": [day.isoformat() for day in DAYS],
        "stations": len(development_stations()),
        "turned_away_with_no_moves": round(sum(one.no_move for one in anyone), 1),
    }
    for agent, days in scores.items():
        found[agent] = {
            "runs": sum(one.runs for one in days),
            "saved": round(sum(one.saved for one in days), 1),
            "saved_at_half": round(sum(one.saved_at_half for one in days), 1),
        }
    found["with_proposal"]["kept"] = kept
    given, alone = found["with_proposal"], found["choosing_alone"]
    met = all(alone[estimate] > given[estimate] for estimate in ("saved", "saved_at_half"))
    return found | {"met_the_rule": met, "verdict": MET if met else NOT_MET}


async def _run_all(sessions: Sessions, tools: Tools) -> None:
    """Both agents' days, side by side; within one day the hours go one at a time."""

    async def one(agent: str, day: datetime.date) -> None:
        label = label_of(agent, day)
        cost = await cases.run_day(
            sessions,
            day,
            development_stations(),
            label=label,
            tools=dataclasses.replace(tools, task=AGENTS[agent]),
            now=lambda: datetime.datetime.now(datetime.UTC),
        )
        log.info("experiment_day_finished", label=label, cost_usd=round(cost, 2))

    async with asyncio.TaskGroup() as group:
        for agent, day in itertools.product(AGENTS, DAYS):
            group.create_task(one(agent, day))


async def _kept(sessions: Sessions) -> int:
    """How many answers of the agent with a proposal kept it, read from what each run sent."""
    # Through the saved decisions: an hour that was run again left its first runs behind.
    calls, runs, made = tables.ToolCall, tables.AgentRun, tables.StationDecision
    labels = [label_of("with_proposal", day) for day in DAYS]
    async with sessions() as session:
        sent = await session.scalars(
            sqlalchemy.select(calls.arguments)
            .join(runs, runs.agent_run_id == calls.agent_run_id)
            .join(made, made.agent_run_id == runs.agent_run_id)
            .where(runs.label.in_(labels), calls.tool == SUBMIT_DECISION, calls.ok)
        )
        return sum(answer["move"]["decision"] == "keep" for answer in sent)


async def _main(arguments: argparse.Namespace) -> None:
    """Run what isn't run yet, score every day, and save the comparison."""
    async with one_hour.open_sessions() as sessions:
        if not arguments.score_only:
            async with one_hour.open_tools(llm.MODEL, sessions) as tools:
                await _run_all(sessions, tools)
        stations = development_stations()
        scores = {
            agent: [
                await cases.score_day(sessions, day, stations, label=label_of(agent, day))
                for day in DAYS
            ]
            for agent in AGENTS
        }
        result = summary(scores, await _kept(sessions))
    await asyncio.to_thread(arguments.out.write_text, json.dumps(result, indent=2) + "\n")
    log.info("experiment_scored", out=str(arguments.out))


def main(argv: Sequence[str] | None = None) -> None:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the JSON file to write")
    parser.add_argument("--score-only", action="store_true", help="run nothing; score what's saved")
    arguments = parser.parse_args(argv)
    configure_logging("INFO")
    asyncio.run(_main(arguments))


if __name__ == "__main__":
    main()
