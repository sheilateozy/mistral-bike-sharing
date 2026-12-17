"""Run both agents on the same station days, several times each, and compare the riders saved.

    DATABASE_URL=... LLM_DATABASE_URL=... python -m velib.evals.experiments.no_proposal \\
        --out results.json [--model claude-opus-5-5] [--repeats 3] [--at-once 8] [--score-only]

"with_proposal" is the agent as it runs every hour; "no_proposal" is `task.py`. Both get
the same model, forecast, data, tools and hours. The databases named must be a copy with no
live hours. A stopped run carries on where it was.

The model is the agent's own, Mistral Large, unless `--model` names Claude. Claude's
result says how the two setups compare on Claude, not on Mistral Large.
"""

import argparse
import asyncio
import contextlib
import datetime
import itertools
import json
import pathlib
import statistics
from collections.abc import Sequence
from typing import Any, Final

import anthropic
import structlog

from velib.agent.job.__main__ import LLM_SCHEMAS
from velib.agent.job.run import Sessions, Tools
from velib.agent.job.setup import login
from velib.agent.review import model
from velib.agent.review.config import get_review_settings
from velib.agent.review.station.task import StationTask
from velib.agent.review.tools import search, sql
from velib.evals.experiments import cases
from velib.evals.experiments.cases import Case, CaseScore
from velib.evals.experiments.claude_model import CALL_SECONDS, ClaudeChatModel
from velib.evals.experiments.no_proposal.task import NoProposalTask
from velib.evals.judges.claude import OPUS
from velib.evals.judges.config import get_judge_settings
from velib.shared import db
from velib.shared.config import DatabaseSettings
from velib.shared.logs import configure_logging

log = structlog.get_logger()

_8_DEC: Final = datetime.date(2026, 12, 8)
_10_DEC: Final = datetime.date(2026, 12, 10)
# Picked before any run, on 17 Dec 2026: of the two days the current agent had run, the
# station days with the most riders turned away when no bike is moved, one per station.
CASES: Final = (
    Case(1056715831, _10_DEC),  # Marché Saint-Germain
    Case(100798076, _10_DEC),  # Danton - Serpente
    Case(66491367, _8_DEC),  # Beaubourg - Michel-le-Comte
    Case(129025451, _10_DEC),  # Douai - Bruxelles
    Case(66491407, _10_DEC),  # Haies - Réunion
)
AGENTS: Final = {"with_proposal": StationTask, "no_proposal": NoProposalTask}


def label_of(agent: str, repeat: int, case: Case) -> str:
    """The replay label of one pass: one agent, one repeat, one case."""
    return f"{agent}-{repeat}-{case.station_id}"


def summary(scores: dict[str, list[list[CaseScore]]]) -> dict[str, Any]:
    """The riders each agent saved, by case and repeat, with the calculation's own.

    `scores` holds each agent's passes by repeat, then by case in `CASES`'s order. The
    spread is the lowest and the highest of the repeats' totals.
    """
    anyone = next(iter(scores.values()))[0]
    found: dict[str, Any] = {
        "cases": [
            {
                "station_id": case.station_id,
                "day": case.day.isoformat(),
                "turned_away_with_no_move": one.no_move,
                "calculation_saved": one.saved("code"),
            }
            for case, one in zip(CASES, anyone, strict=True)
        ],
        "calculation_total": sum(one.saved("code") for one in anyone),
        "agents": {},
    }
    for agent, repeats in scores.items():
        totals = [sum(one.saved("agent") for one in passes) for passes in repeats]
        found["agents"][agent] = {
            "saved_by_case": [
                [one.saved("agent") for one in one_case] for one_case in zip(*repeats, strict=True)
            ],
            "runs_by_case": [
                [one.runs for one in one_case] for one_case in zip(*repeats, strict=True)
            ],
            "totals": totals,
            "average_total": statistics.fmean(totals),
            "spread": [min(totals), max(totals)],
        }
    return found


async def _run_all(sessions: Sessions, tools: dict[str, Tools], repeats: int, at_once: int) -> None:
    """Every pass, `at_once` at a time: first repeats first, both agents side by side."""
    room = asyncio.Semaphore(at_once)

    async def one(agent: str, repeat: int, case: Case) -> None:
        async with room:
            label = label_of(agent, repeat, case)
            cost = await cases.run_case(
                sessions,
                case,
                label=label,
                tools=tools[agent],
                now=lambda: datetime.datetime.now(datetime.UTC),
            )
            log.info("experiment_pass_finished", label=label, cost_usd=round(cost, 2))

    async with asyncio.TaskGroup() as group:
        for repeat, case, agent in itertools.product(range(1, repeats + 1), CASES, AGENTS):
            group.create_task(one(agent, repeat, case))


async def _main(arguments: argparse.Namespace) -> None:
    """Run what isn't run yet, score every pass, and save the comparison."""
    async with contextlib.AsyncExitStack() as cleanup:
        engine = db.make_engine(DatabaseSettings().database_url)
        cleanup.push_async_callback(engine.dispose)
        sessions = db.make_session_factory(engine)
        await cases.check_throwaway(sessions)
        if not arguments.score_only:
            settings = get_review_settings()
            query_engine = sql.make_query_engine(settings.llm_database_url.get_secret_value())
            cleanup.push_async_callback(query_engine.dispose)
            await login.check_query_login(query_engine)
            exa = search.make_exa_client(settings.exa_api_key)
            cleanup.push_async_callback(exa.aclose)
            chat: model.ChatModel
            if arguments.model == OPUS:
                key = get_judge_settings().anthropic_api_key.get_secret_value()
                claude = anthropic.AsyncAnthropic(api_key=key, timeout=CALL_SECONDS, max_retries=2)
                cleanup.push_async_callback(claude.close)
                chat = ClaudeChatModel(claude)
            else:
                chat = model.MistralChatModel(model.make_mistral_client(settings.mistral_api_key))
            tools = {
                agent: Tools(
                    model=chat,
                    queries=sql.QueryRunner(query_engine, LLM_SCHEMAS),
                    search_for=lambda at: search.ExaSearch(exa, at),
                    task=task,
                )
                for agent, task in AGENTS.items()
            }
            await _run_all(sessions, tools, arguments.repeats, arguments.at_once)
        scores = {
            agent: [
                [
                    await cases.score_case(sessions, case, label=label_of(agent, repeat, case))
                    for case in CASES
                ]
                for repeat in range(1, arguments.repeats + 1)
            ]
            for agent in AGENTS
        }
    text = json.dumps({"model": arguments.model, **summary(scores)}, indent=2)
    await asyncio.to_thread(arguments.out.write_text, text)
    log.info("experiment_scored", out=str(arguments.out))


def main(argv: Sequence[str] | None = None) -> None:
    """The command line: see the module's docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the JSON file to write")
    parser.add_argument("--model", choices=(model.MODEL, OPUS), default=model.MODEL)
    parser.add_argument("--repeats", type=int, default=3, help="passes of each agent on each case")
    parser.add_argument("--at-once", type=int, default=8, help="how many passes run side by side")
    parser.add_argument("--score-only", action="store_true", help="run nothing; score what's saved")
    arguments = parser.parse_args(argv)
    configure_logging("INFO")
    asyncio.run(_main(arguments))


if __name__ == "__main__":
    main()
