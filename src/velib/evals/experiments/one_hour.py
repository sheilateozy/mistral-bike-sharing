"""Ask the agent about one station at one hour, and read back the answer it saved.

For the experiments that grade single answers, not a day's riders. The agent runs through
the hourly job's own code, so it gets the context, the tools and the checks it gets live.
"""

import asyncio
import contextlib
import dataclasses
import datetime
import json
import pathlib
import uuid
from collections.abc import AsyncGenerator, Callable, Sequence
from typing import Any, Final

import anthropic
import sqlalchemy
import structlog

from velib.agent import tables
from velib.agent.job.__main__ import LLM_SCHEMAS
from velib.agent.job.run import Sessions, Tools
from velib.agent.job.setup import login
from velib.agent.review import model
from velib.agent.review.config import get_review_settings
from velib.agent.review.tools import search, sql
from velib.evals.experiments import cases
from velib.evals.experiments.claude_model import CALL_SECONDS, ClaudeChatModel
from velib.evals.judges.claude import OPUS
from velib.evals.judges.config import get_judge_settings
from velib.shared import db
from velib.shared.config import DatabaseSettings

log = structlog.get_logger()

# How the name of a database with a planted fault ends.
PLANTED: Final = "_planted"
# The models an experiment may run on: the agent's own, and Claude.
MODELS: Final = (model.MODEL, OPUS)


@dataclasses.dataclass(frozen=True)
class Question:
    """One station at one hour, under a label of its own, so no run reads another's note."""

    label: str
    station_id: int
    clock: datetime.datetime


@dataclasses.dataclass(frozen=True)
class Answer:
    """What the agent saved, beside the move the calculation proposed."""

    agent_run_id: uuid.UUID
    model: str
    proposed_direction: str | None
    proposed_bikes: int
    direction: str | None
    bikes: int
    reason: str
    reports: tuple[str, ...]
    report_reasons: tuple[str, ...]
    searches: int

    @property
    def kept(self) -> bool:
        """Whether the saved move is the proposed one: the same bikes, the same way."""
        return (self.direction, self.bikes) == (self.proposed_direction, self.proposed_bikes)


async def ask(
    sessions: Sessions,
    question: Question,
    *,
    tools: Tools,
    now: Callable[[], datetime.datetime],
) -> Answer:
    """The agent's answer to `question`: the saved one if it was asked before, else a new run.

    Raises:
        ValueError: The station got no run at this hour, such as one on neither list.
    """
    saved = await _saved(sessions, question)
    if saved is None:
        await cases.run_one_hour(
            sessions,
            question.clock,
            question.station_id,
            label=question.label,
            tools=tools,
            now=now,
        )
        saved = await _saved(sessions, question)
    if saved is None:
        raise ValueError(f"{question.label}: the station got no run at this hour")
    return saved


async def ask_all(
    sessions: Sessions, questions: Sequence[tuple[Question, Tools]], *, at_once: int
) -> dict[str, Answer]:
    """Every question's answer by its label, `at_once` at a time.

    A question that can't be answered is logged and left out; the others still run.
    """
    room = asyncio.Semaphore(at_once)
    answers: dict[str, Answer] = {}

    async def one(question: Question, tools: Tools) -> None:
        async with room:
            try:
                answers[question.label] = await ask(
                    sessions, question, tools=tools, now=lambda: datetime.datetime.now(datetime.UTC)
                )
            except (RuntimeError, ValueError) as error:
                log.warning("experiment_question_failed", label=question.label, why=str(error))

    async with asyncio.TaskGroup() as group:
        for question, tools in questions:
            group.create_task(one(question, tools))
    return answers


async def save(out: pathlib.Path, result: dict[str, Any]) -> None:
    """Write the result to `out`; ends the command as failed if a question has no answer."""
    await asyncio.to_thread(out.write_text, json.dumps(result, indent=2, default=str))
    log.info("experiment_scored", out=str(out), unanswered=result["unanswered"])
    if result["unanswered"]:
        raise SystemExit("some questions have no answer: run the same command again")


async def _saved(sessions: Sessions, question: Question) -> Answer | None:
    """The agent's own saved answer to `question`, or None."""
    decisions, hours, needs = tables.StationDecision, tables.AgentHour, tables.Need
    runs, calls = tables.AgentRun, tables.ToolCall
    async with sessions() as session:
        found = (
            await session.execute(
                sqlalchemy.select(decisions, needs, runs.agent_run_id, runs.model)
                .join(hours, hours.hour_id == decisions.hour_id)
                .join(runs, runs.agent_run_id == decisions.agent_run_id)
                .outerjoin(
                    needs,
                    sqlalchemy.and_(
                        needs.hour_id == decisions.hour_id,
                        needs.station_id == decisions.station_id,
                    ),
                )
                .where(
                    hours.run_kind == tables.RunKind.REPLAY,
                    hours.label == question.label,
                    decisions.clock == question.clock,
                    decisions.station_id == question.station_id,
                    decisions.source == tables.DecisionSource.AGENT,
                )
            )
        ).one_or_none()
        if found is None:
            return None
        decision, need, run_id, model_name = found
        searches = await session.scalar(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(calls)
            .where(calls.agent_run_id == run_id, calls.tool == "web_search")
        )
    proposed = 0 if need is None else need.bikes_needed or 0
    return Answer(
        agent_run_id=run_id,
        model=model_name,
        proposed_direction=need.direction if need is not None and proposed else None,
        proposed_bikes=proposed,
        direction=decision.direction,
        bikes=decision.bikes_needed,
        reason=decision.reason or "",
        reports=tuple(report["kind"] for report in decision.reports),
        report_reasons=tuple(report["reason"] for report in decision.reports),
        searches=searches or 0,
    )


async def check_database(sessions: Sessions, *, planted: bool) -> None:
    """Refuse a database with live hours, or one whose name says the wrong thing about a fault.

    A planted fault stays in its database, and later hours' averages count it. So it goes
    only into a copy named `..._planted`, and nothing else runs on such a copy.
    """
    await cases.check_throwaway(sessions)
    async with sessions() as session:
        name = await session.scalar(sqlalchemy.select(sqlalchemy.func.current_database()))
    if str(name).endswith(PLANTED) != planted:
        raise ValueError(
            f"{name}: {'plant a fault only in' if planted else 'nothing else runs on'} "
            f"a copy whose name ends in {PLANTED}"
        )


@contextlib.asynccontextmanager
async def open_sessions(*, planted: bool = False) -> AsyncGenerator[Sessions]:
    """Sessions on the database DATABASE_URL names, once `check_database` lets it through."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        sessions = db.make_session_factory(engine)
        await check_database(sessions, planted=planted)
        yield sessions
    finally:
        await engine.dispose()


@contextlib.asynccontextmanager
async def open_tools(model_name: str, sessions: Sessions) -> AsyncGenerator[Tools]:
    """What the agent runs with: `model_name`, its own database login, and the live web search.

    Raises ValueError when that login is on another database than `sessions`: the agent
    would look at other data than its brief. Each search leaves out the pages published
    after the hour it is asked at.
    """
    async with contextlib.AsyncExitStack() as cleanup:
        settings = get_review_settings()
        query_engine = sql.make_query_engine(settings.llm_database_url.get_secret_value())
        cleanup.push_async_callback(query_engine.dispose)
        await login.check_query_login(query_engine)
        async with query_engine.connect() as connection, sessions() as session:
            name = sqlalchemy.select(sqlalchemy.func.current_database())
            if await connection.scalar(name) != await session.scalar(name):
                raise ValueError("DATABASE_URL and LLM_DATABASE_URL name two databases")
        exa = search.make_exa_client(settings.exa_api_key)
        cleanup.push_async_callback(exa.aclose)
        chat: model.ChatModel
        if model_name == OPUS:
            key = get_judge_settings().anthropic_api_key.get_secret_value()
            claude = anthropic.AsyncAnthropic(api_key=key, timeout=CALL_SECONDS, max_retries=2)
            cleanup.push_async_callback(claude.close)
            chat = ClaudeChatModel(claude)
        else:
            chat = model.MistralChatModel(model.make_mistral_client(settings.mistral_api_key))
        yield Tools(
            model=chat,
            queries=sql.QueryRunner(query_engine, LLM_SCHEMAS),
            search_for=lambda at: search.ExaSearch(exa, at),
        )
