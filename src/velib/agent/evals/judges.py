"""Where the two judges run, grounded and sound (spec, "When each metric runs").

Both need only the saved run, so they run in three places, all through `judge_saved`:

- Live, straight after a run: the agent job hands each run whose own answer was just
  committed to `live_hook`, in the station's own async task. The answer is saved
  first, so a slow or failed judge never touches it. The job stops the judges with
  the hour's runs, at 35 past.
- Live, the catch-up: the job's last step (`python -m velib.agent.evals --write-scores
  --live`) writes the score rows first, then judges every live run of the last 24
  hours that still lacks a row, in the time it has left.
- By command, for a replay label: `python -m velib.agent.evals --judge --label X`,
  which skips runs already judged unless `--redo` is given.

Each check gets `CHECK_SECONDS`. A check that fails, for any reason, or runs out of
time, writes no row and is logged: the run counts as not judged, and a later catch-up tries again.
Only runs that ended with the agent's own answer are judged; a run that failed, where
code's move stood, has nothing to judge.
"""

import asyncio
import dataclasses
import datetime
import uuid
from collections.abc import Callable, Sequence
from typing import Final

import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib.agent import tables
from velib.agent.evals import claude, eval_rows, grounding, store, trace_judge
from velib.agent.evals.eval_rows import EvalRow
from velib.agent.evals.saved_runs import SavedRun, station_place
from velib.agent.evals.score import SessionFactory
from velib.agent.evals.table import Eval
from velib.agent.job.run import JudgeRun, RunSet
from velib.agent.review.loop import RunRecord
from velib.agent.review.station.facts import StationFacts
from velib.models import Station

log = structlog.get_logger()

METRICS: Final = ("grounding", "trace_judge")
CHECK_SECONDS: Final = 180
# How far back the live catch-up looks for runs with no row.
CATCH_UP: Final = datetime.timedelta(hours=24)
# Runs judged at once in a set; each run's two checks go at the same time too. Kept low
# so a catch-up of many runs stays under the API's rate limit; a limit hit anyway waits.
AT_ONCE: Final = 3


@dataclasses.dataclass(frozen=True)
class Unjudged:
    """A run, and the metrics it has no row for yet (all of them, when redone)."""

    run: SavedRun
    missing: tuple[str, ...]


async def judge_saved(
    session_factory: SessionFactory,
    asker: claude.Asker,
    run: SavedRun,
    metrics: Sequence[str] = METRICS,
) -> list[EvalRow]:
    """Judge `run` on `metrics`, at the same time; give the rows that came back.

    Each row is saved as soon as its check ends, so a stop keeps what is done.
    """
    found = await asyncio.gather(
        *(_check(session_factory, metric, run, asker) for metric in metrics)
    )
    return [row for row in found if row is not None]


async def _check(
    session_factory: SessionFactory, metric: str, run: SavedRun, asker: claude.Asker
) -> EvalRow | None:
    """One metric's row for `run`, saved; None, logged, when the check gave no answer in time."""
    try:
        async with asyncio.timeout(CHECK_SECONDS):
            if metric == "grounding":
                grounded = await grounding.ground(run, asker)
                row, spent = eval_rows.grounding(run, grounded), grounded.usage
            else:
                judged = await trace_judge.judge(run, asker)
                row, spent = eval_rows.trace_judge(run, judged), judged.usage
    except claude.CallFailed as failed:
        _not_judged(metric, run, str(failed))
        return None
    except TimeoutError:
        _not_judged(metric, run, f"no answer within {CHECK_SECONDS} seconds")
        return None
    except Exception as error:  # noqa: BLE001 - one run's bug must not stop the set's other runs
        # Its type only, as for an API error: its text can quote the run.
        _not_judged(metric, run, f"failed: {type(error).__name__}")
        return None
    await store.save_rows(session_factory, [row])
    log.info(
        "run_judged",
        metric=metric,
        agent_run_id=str(run.agent_run_id),
        value=row.value,
        cost_usd=round(claude.cost_usd(row.judged_by or "", spent), 4),
    )
    return row


def _not_judged(metric: str, run: SavedRun, why: str) -> None:
    log.warning("run_not_judged", metric=metric, agent_run_id=str(run.agent_run_id), why=why)


async def unjudged(
    session_factory: SessionFactory,
    *,
    run_kind: str,
    label: str | None,
    since: datetime.datetime | None = None,
    redo: bool = False,
) -> list[Unjudged]:
    """The set's runs that ended with the agent's own answer and lack a row, oldest first.

    `label` None is the live set's. `since` keeps runs that finished then or later.
    With `redo`, every such run, for every metric.
    """
    run, decision = tables.AgentRun, tables.StationDecision
    query = (
        sqlalchemy.select(
            run, decision, Station.name, Station.station_code, Station.latitude, Station.longitude
        )
        .join(decision, decision.agent_run_id == run.agent_run_id)
        .join(Station, Station.station_id == decision.station_id)
        .where(
            run.run_kind == run_kind,
            run.label.is_(None) if label is None else run.label == label,
            run.status == tables.AgentRunStatus.OK,
            decision.source == tables.DecisionSource.AGENT,
        )
        .order_by(run.finished_at, run.agent_run_id)
    )
    if since is not None:
        query = query.where(run.finished_at >= since)
    async with session_factory() as session:
        found = (await session.execute(query)).all()
        done = await _judged(session, [saved.agent_run_id for saved, *_ in found])
    runs = []
    for saved, made, name, code, latitude, longitude in found:
        missing = (
            METRICS if redo else tuple(m for m in METRICS if (m, saved.agent_run_id) not in done)
        )
        if missing:
            runs.append(
                Unjudged(
                    _saved(saved, made, station_place(name, code, latitude, longitude)), missing
                )
            )
    return runs


async def _judged(
    session: sqlalchemy.ext.asyncio.AsyncSession, runs: Sequence[uuid.UUID]
) -> set[tuple[str, uuid.UUID]]:
    """Which of `runs` already have a row, as (metric, run)."""
    found = await session.execute(
        sqlalchemy.select(Eval.metric, Eval.agent_run_id).where(
            Eval.agent_run_id.in_(runs), Eval.metric.in_(METRICS)
        )
    )
    return {(metric, run) for metric, run in found if run is not None}


def _saved(run: tables.AgentRun, made: tables.StationDecision, place: str) -> SavedRun:
    """A saved run with the answer its decision holds, at its station."""
    return SavedRun(
        agent_run_id=run.agent_run_id,
        station_place=place,
        run_kind=run.run_kind,
        label=run.label,
        clock=run.clock,
        prompt_version=run.prompt_version,
        messages=run.messages,
        answer={
            "move": {
                "decision": made.decision,
                "direction": made.direction,
                "bikes_needed": made.bikes_needed,
                "by_when": made.by_when,
                "reason": made.reason,
            },
            "reports": made.reports,
            "note_for_next_run": made.note_for_next_run,
        },
    )


async def judge_set(
    session_factory: SessionFactory,
    make: Callable[[], claude.Asker],
    *,
    run_kind: str,
    label: str | None,
    since: datetime.datetime | None = None,
    redo: bool = False,
    seconds: float | None = None,
) -> int:
    """Judge the set's runs that lack a row, `AT_ONCE` at a time; give how many got every row.

    `seconds` caps the whole set: the runs judged by then keep their rows, the rest
    wait for the next catch-up. `make` gives the asker only when a run waits, so a
    write with nothing to judge needs no key.
    """
    runs = await unjudged(session_factory, run_kind=run_kind, label=label, since=since, redo=redo)
    if not runs:
        log.info("judges_finished", run_kind=run_kind, label=label, runs=0, done=0)
        return 0
    asker = make()
    room = asyncio.Semaphore(AT_ONCE)
    whole = 0

    async def one(found: Unjudged) -> None:
        nonlocal whole
        async with room:
            rows = await judge_saved(session_factory, asker, found.run, found.missing)
        whole += len(rows) == len(found.missing)

    try:
        async with asyncio.timeout(seconds), asyncio.TaskGroup() as group:
            for found in runs:
                group.create_task(one(found))
    except TimeoutError:
        log.warning("judges_stopped", run_kind=run_kind, label=label, runs=len(runs), done=whole)
    log.info("judges_finished", run_kind=run_kind, label=label, runs=len(runs), done=whole)
    return whole


async def _place(session_factory: SessionFactory, station_id: int) -> str:
    """The station as the judges are told it, from public.stations."""
    async with session_factory() as session:
        found = (
            await session.execute(
                sqlalchemy.select(
                    Station.name, Station.station_code, Station.latitude, Station.longitude
                ).where(Station.station_id == station_id)
            )
        ).one()
    return station_place(*found)


def live_hook(session_factory: SessionFactory, make: Callable[[], claude.Asker]) -> JudgeRun:
    """The agent job's hook: judge a run whose own answer was just committed.

    `make` gives the asker at the first run, not when the job starts: a missing key then
    fails the station's judges, which the job logs, and never the hour.
    """

    async def judge(record: RunRecord, run_set: RunSet, station: StationFacts) -> None:
        run = SavedRun(
            agent_run_id=record.agent_run_id,
            run_kind=run_set.run_kind,
            label=run_set.label,
            clock=station.clock,
            station_place=await _place(session_factory, station.station_id),
            prompt_version=record.prompt_version,
            messages=record.messages,
            answer=record.answer or {},
        )
        await judge_saved(session_factory, make(), run)

    return judge
