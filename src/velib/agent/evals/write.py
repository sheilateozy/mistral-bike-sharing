"""Score one run set's saved runs and its days, and write the rows to `agent.evals`.

Writes `move_saves` (one row per saved run) and `day_saves_so_far` (one row per Paris
day and hour of the set's days); the other metrics wait for the eval design.
"""

from collections.abc import Sequence

import sqlalchemy

from velib.agent import tables
from velib.agent.evals import eval_rows, score, store
from velib.agent.evals.eval_rows import EvalRow
from velib.agent.evals.score import SessionFactory
from velib.agent.job.run import RunSet


async def write_scores(
    session_factory: SessionFactory, run_set: RunSet, stations: Sequence[int]
) -> list[EvalRow]:
    """Score `run_set` on `stations`, write the rows, and give them."""
    scored = await score.score_run_set(
        session_factory, run_kind=run_set.run_kind, label=run_set.label, stations=stations
    )
    rows = [
        *eval_rows.move_saves([eval_rows.card(run) for run in scored.runs], run_set),
        *eval_rows.day_saves_so_far(scored.hours, run_set),
    ]
    await store.save_rows(session_factory, rows)
    return rows


async def run_sets(session_factory: SessionFactory) -> list[RunSet]:
    """Every run set with a finished hour: live, and each replay label."""
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(tables.AgentHour.run_kind, tables.AgentHour.label)
            .where(tables.AgentHour.status == tables.HourStatus.OK)
            .distinct()
            .order_by(tables.AgentHour.run_kind, tables.AgentHour.label)
        )
        return [RunSet(tables.RunKind(run_kind), label) for run_kind, label in found]
