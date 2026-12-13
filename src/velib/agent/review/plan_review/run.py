"""Reviews every station of one plan run that still waits for its review, and publishes each.

Each station gets its own run, up to ten at once. Whatever happens to a run, its
station is published: the reviewed move if the run ended with a decision, and
the draft marked "not reviewed" if it did not.
"""

import asyncio
import datetime
import uuid
from collections.abc import Callable
from typing import Final

import pydantic
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio
import structlog

from velib.agent import tables
from velib.agent.review import store
from velib.agent.review.loop import Clock, RunRecord, run_task
from velib.agent.review.model import ChatModel
from velib.agent.review.plan_review import prompt
from velib.agent.review.plan_review.brief import render_brief
from velib.agent.review.plan_review.decision import TASK_NAME, PlanReviewTask, StationDraft
from velib.agent.review.plan_review.facts import FactsMissing, load_facts
from velib.agent.review.search import SearchBackend
from velib.agent.review.sql import QueryRunner

logger = structlog.get_logger()

# How many stations are reviewed at the same time.
RUNS_AT_ONCE: Final = 10
# The reason a dispatcher reads when the review gave no decision.
NOT_REVIEWED_REASON: Final = (
    "The review did not finish, so the draft is published as it is, not reviewed."
)
UNPUBLISHED: Final = "unpublished"

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


class ReviewSummary(pydantic.BaseModel):
    """What one call did: how many stations ended in each state, and what it cost.

    `unpublished` lists the stations whose result could not be saved at all; their
    plan rows still say "pending".
    """

    model_config = pydantic.ConfigDict(frozen=True)

    plan_run_id: uuid.UUID
    kept: int
    changed: int
    not_reviewed: int
    unpublished: list[int]
    cost_usd: float


class _AlreadyPublished(Exception):
    """Another process published this station first, so this run's result is dropped."""


def _failed(
    agent_run_id: uuid.UUID, model: str, started_at: datetime.datetime, error: str, clock: Clock
) -> RunRecord:
    """The record of a run that gave no decision and has nothing else worth saving."""
    return RunRecord(
        agent_run_id=agent_run_id,
        task=TASK_NAME,
        model=model,
        prompt_version=prompt.PROMPT_VERSION,
        started_at=started_at,
        finished_at=clock(),
        turns=0,
        status="failed",
        answer=None,
        error=error,
        input_tokens=0,
        output_tokens=0,
        cost_usd=0.0,
        messages=[],
        tool_calls=[],
    )


def outcome(plan: tables.Plan, record: RunRecord) -> tuple[tables.Review, int, str]:
    """What a run means for its plan row: the review's state, the final move and the reason."""
    answer = record.answer
    if record.status != tables.AgentRunStatus.OK or answer is None:
        return tables.Review.NOT_REVIEWED, plan.draft_move, NOT_REVIEWED_REASON
    if answer["decision"] == tables.Decision.CHANGE:
        return tables.Review.CHANGED, answer["move"], answer["reason"]
    return tables.Review.KEPT, plan.draft_move, answer["reason"]


async def _publish(sessions: Sessions, plan: tables.Plan, record: RunRecord, clock: Clock) -> str:
    """Save `record` and write its result into the plan row, in one transaction."""
    review, final_move, reason = outcome(plan, record)
    async with sessions.begin() as session:
        store.add_run(
            session,
            record,
            plan_run_id=plan.plan_run_id,
            station_id=plan.station_id,
            run_kind=plan.run_kind,
            label=plan.label,
        )
        await session.flush()
        updated = await session.scalar(
            sqlalchemy.update(tables.Plan)
            .where(
                tables.Plan.plan_run_id == plan.plan_run_id,
                tables.Plan.station_id == plan.station_id,
                tables.Plan.review == tables.Review.PENDING,
            )
            .values(
                review=review,
                final_move=final_move,
                reason=store.storable(reason),
                agent_run_id=record.agent_run_id,
                published_at=clock(),
            )
            .returning(tables.Plan.station_id)
        )
        if updated is None:
            raise _AlreadyPublished
    return review


async def _review(
    plan: tables.Plan,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    model: ChatModel,
    queries: QueryRunner,
    search: SearchBackend,
    clock: Clock,
    agent_run_id: uuid.UUID,
) -> RunRecord:
    """Build the station's brief and run its review; a run that can't start is a failed run."""
    started_at = clock()
    try:
        async with engine.connect() as connection:
            facts = await load_facts(connection, plan)
        station = StationDraft(
            station_id=plan.station_id,
            docks=facts.station.docks,
            count_at_0130=facts.station.count_at_0130,
            draft_move=plan.draft_move,
        )
        return await run_task(
            PlanReviewTask(station, render_brief(facts)),
            agent_run_id=agent_run_id,
            model=model,
            queries=queries,
            search=search,
            clock=clock,
        )
    except FactsMissing as missing:
        logger.warning("plan_review_brief_missing", station_id=plan.station_id, why=str(missing))
        return _failed(
            agent_run_id, model.name, started_at, f"No brief could be built: {missing}.", clock
        )
    except Exception as error:
        # One station's bug must not stop the other nine: it is logged with its
        # traceback, and the draft is published as not reviewed.
        logger.exception("plan_review_run_crashed", station_id=plan.station_id)
        # Only the error's kind is saved: its text can hold connection details.
        return _failed(
            agent_run_id,
            model.name,
            started_at,
            f"The run crashed ({type(error).__name__}).",
            clock,
        )


async def _review_and_publish(
    plan: tables.Plan,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    sessions: Sessions,
    model: ChatModel,
    queries: QueryRunner,
    search: SearchBackend,
    clock: Clock,
    new_run_id: Callable[[], uuid.UUID],
) -> tuple[str, float]:
    """Review one station and publish the result; returns its state and the run's cost.

    If the whole record can't be saved, the draft is still published as not
    reviewed, with a bare run row that says why.
    """
    record = await _review(plan, engine, model, queries, search, clock, new_run_id())
    try:
        return await _publish(sessions, plan, record, clock), record.cost_usd
    except _AlreadyPublished:
        logger.warning("plan_review_already_published", station_id=plan.station_id)
        return tables.Review.NOT_REVIEWED, record.cost_usd
    except sqlalchemy.exc.SQLAlchemyError:
        logger.exception("plan_review_save_failed", station_id=plan.station_id)
    bare = _failed(
        record.agent_run_id, record.model, record.started_at, "The run could not be saved.", clock
    )
    try:
        return await _publish(sessions, plan, bare, clock), record.cost_usd
    except _AlreadyPublished, sqlalchemy.exc.SQLAlchemyError:
        logger.exception("plan_review_not_published", station_id=plan.station_id)
        return UNPUBLISHED, record.cost_usd


async def review_plan_run(
    plan_run_id: uuid.UUID,
    *,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    model: ChatModel,
    queries: QueryRunner,
    search: SearchBackend,
    clock: Clock,
    new_run_id: Callable[[], uuid.UUID] = uuid.uuid4,
) -> ReviewSummary:
    """Review every station of `plan_run_id` whose review is still pending.

    `engine` is the program's own login: it reads the brief's facts and writes the
    results. `queries` runs the model's SQL, on its own read-only login. A station
    that needs no review (`not_needed`) and one already published are left alone.
    """
    sessions = sqlalchemy.ext.asyncio.async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        plans = (
            await session.scalars(
                sqlalchemy.select(tables.Plan)
                .where(
                    tables.Plan.plan_run_id == plan_run_id,
                    tables.Plan.review == tables.Review.PENDING,
                )
                .order_by(tables.Plan.station_id)
            )
        ).all()
    gate = asyncio.Semaphore(RUNS_AT_ONCE)

    async def one(plan: tables.Plan) -> tuple[str, float]:
        async with gate:
            return await _review_and_publish(
                plan, engine, sessions, model, queries, search, clock, new_run_id
            )

    async with asyncio.TaskGroup() as group:
        running = [group.create_task(one(plan)) for plan in plans]
    results = [task.result() for task in running]
    states = [state for state, _ in results]
    summary = ReviewSummary(
        plan_run_id=plan_run_id,
        kept=states.count(tables.Review.KEPT),
        changed=states.count(tables.Review.CHANGED),
        not_reviewed=states.count(tables.Review.NOT_REVIEWED),
        unpublished=[
            plan.station_id
            for plan, state in zip(plans, states, strict=True)
            if state == UNPUBLISHED
        ],
        cost_usd=sum(cost for _, cost in results),
    )
    logger.info("plan_review_finished", **summary.model_dump(mode="json"))
    return summary
