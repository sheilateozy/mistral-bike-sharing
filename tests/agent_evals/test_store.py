"""The score rows: written to `agent.evals` by key, so a re-run replaces and never duplicates."""

import datetime
import decimal
import uuid

import pytest
import sqlalchemy
import sqlalchemy.exc

from tests.agent_rows import SessionFactory, save, utc
from tests.test_agent_tables import agent_run
from velib.agent import tables
from velib.agent.evals.eval_rows import EvalRow
from velib.agent.evals.store import save_rows
from velib.agent.evals.table import Eval

T = utc(12, 2, 8)
DAY = datetime.date(2026, 12, 2)
RUN = uuid.UUID(int=41)


async def _stored(session_factory: SessionFactory) -> list[tuple[object, ...]]:
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(
                Eval.metric,
                Eval.agent_run_id,
                Eval.run_kind,
                Eval.label,
                Eval.paris_day,
                Eval.clock,
                Eval.value,
                Eval.details,
            ).order_by(Eval.metric, Eval.clock)
        )
        return [tuple(row) for row in found]


async def test_a_rerun_replaces_each_row_by_its_key_and_never_adds_a_second(
    session_factory: SessionFactory,
) -> None:
    await save(
        session_factory,
        tables.AgentRun,
        [agent_run(agent_run_id=RUN, plan_run_id=None, task="station", clock=T)],
    )

    def rows(saved: float, so_far: float) -> list[EvalRow]:
        details = {"outcome": "full" if saved > 0 else None, "unscored": None}
        return [
            EvalRow("move_saves", "replay", "set-a", saved, details, agent_run_id=RUN),
            # Live has no label; NULL is one key, not a new one each time.
            EvalRow("day_saves_so_far", "live", None, so_far, None, paris_day=DAY, clock=T),
            EvalRow("day_saves_so_far", "replay", "set-a", so_far, None, paris_day=DAY, clock=T),
        ]

    assert await save_rows(session_factory, rows(1.5, 2.0)) == 3
    assert await save_rows(session_factory, rows(-0.25, 3.125)) == 3

    assert await _stored(session_factory) == [
        ("day_saves_so_far", None, "live", None, DAY, T, decimal.Decimal("3.125"), None),
        ("day_saves_so_far", None, "replay", "set-a", DAY, T, decimal.Decimal("3.125"), None),
        (
            "move_saves",
            RUN,
            "replay",
            "set-a",
            None,
            None,
            decimal.Decimal("-0.25"),
            {
                "outcome": None,
                "unscored": None,
            },
        ),
    ]


async def test_the_table_refuses_a_second_row_for_one_key_and_an_empty_metric(
    session_factory: SessionFactory,
) -> None:
    row = {"metric": "day_saves_so_far", "run_kind": "live", "paris_day": DAY, "clock": T}
    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.insert(Eval).values(row))
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="evals_set_key"):
        async with session_factory() as session, session.begin():
            await session.execute(sqlalchemy.insert(Eval).values(row))
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="metric_not_empty"):
        async with session_factory() as session, session.begin():
            await session.execute(sqlalchemy.insert(Eval).values(row | {"metric": ""}))
    # Any other name is the writer's to refuse: the names not yet tied down may change.
    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.insert(Eval).values(row | {"metric": "proposed_one"}))


async def test_the_writer_keeps_every_digit_and_refuses_two_rows_with_one_key(
    session_factory: SessionFactory,
) -> None:
    third = 0.3333333333333433  # 16 significant digits: a float8 cast would keep 15
    row = EvalRow("day_saves_so_far", "live", None, third, None, paris_day=DAY, clock=T)
    await save_rows(session_factory, [row])
    assert (await _stored(session_factory))[0][6] == decimal.Decimal(repr(third))
    with pytest.raises(ValueError, match="twice"):
        await save_rows(session_factory, [row, row])


async def test_the_writer_refuses_a_metric_it_does_not_know(
    session_factory: SessionFactory,
) -> None:
    unknown = EvalRow("vibes", "live", None, 1.0, None, paris_day=DAY, clock=T)  # ty: ignore[invalid-argument-type] # the wrong name on purpose
    with pytest.raises(ValueError, match="vibes"):
        await save_rows(session_factory, [unknown])
    assert await _stored(session_factory) == []


async def test_deleting_a_run_deletes_its_score_rows(session_factory: SessionFactory) -> None:
    await save(
        session_factory,
        tables.AgentRun,
        [agent_run(agent_run_id=RUN, plan_run_id=None, task="station", clock=T)],
    )
    await save_rows(
        session_factory,
        [EvalRow("move_saves", "replay", "set-a", 1.0, None, agent_run_id=RUN)],
    )
    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.delete(tables.AgentRun))
    assert await _stored(session_factory) == []
