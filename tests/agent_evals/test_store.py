"""The score rows: written to `agent.evals` by key, so a re-run replaces and never duplicates."""

import dataclasses
import datetime
import decimal
import uuid

import pytest
import sqlalchemy
import sqlalchemy.exc
import structlog

from tests.agent_rows import HOUR, SessionFactory, save, utc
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
        [agent_run(agent_run_id=RUN, task="station", clock=T)],
    )

    def rows(saved: float, so_far: float) -> list[EvalRow]:
        details = {"claims": [{"text": "full by 9", "grounded": saved > 0}]}
        return [
            EvalRow("grounding", "replay", "set-a", saved, details, agent_run_id=RUN),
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
            "grounding",
            RUN,
            "replay",
            "set-a",
            None,
            None,
            decimal.Decimal("-0.25"),
            {"claims": [{"text": "full by 9", "grounded": False}]},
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


@pytest.mark.parametrize(
    "metric", ["move_saves", "code_saves", "per_decision", "flags_in_time", "forecast_chances"]
)
async def test_the_writer_refuses_the_dropped_metrics(
    session_factory: SessionFactory, metric: str
) -> None:
    """No decision gets a score of its own any more, and the chance calculation is gone:
    these names are refused like any unknown."""
    dropped = EvalRow(metric, "live", None, 1.0, None, paris_day=DAY, clock=T)  # ty: ignore[invalid-argument-type] # a dropped name on purpose
    with pytest.raises(ValueError, match=metric):
        await save_rows(session_factory, [dropped])


async def test_deleting_a_run_deletes_its_score_rows(session_factory: SessionFactory) -> None:
    await save(
        session_factory,
        tables.AgentRun,
        [agent_run(agent_run_id=RUN, task="station", clock=T)],
    )
    await save_rows(
        session_factory,
        [EvalRow("grounding", "replay", "set-a", 1.0, None, agent_run_id=RUN)],
    )
    async with session_factory() as session, session.begin():
        await session.execute(sqlalchemy.delete(tables.AgentRun))
    assert await _stored(session_factory) == []


async def test_a_live_row_whose_value_changes_is_written_with_a_warning(
    session_factory: SessionFactory,
) -> None:
    """A written live row should never change (see `write`); if one does, the write goes
    ahead and says which row, and from what to what. A replay set may change quietly."""
    await save(session_factory, tables.AgentRun, [agent_run(agent_run_id=RUN)])
    first = [
        EvalRow("day_saves_so_far", "live", None, 1.5, None, paris_day=DAY, clock=T),
        EvalRow("day_saves_so_far", "live", None, 2.0, None, paris_day=DAY, clock=T + HOUR),
        EvalRow("grounding", "live", None, 3.0, None, agent_run_id=RUN),
        EvalRow("day_saves_so_far", "replay", "night-a", 1.0, None, paris_day=DAY, clock=T),
    ]
    await save_rows(session_factory, first)
    again = [
        dataclasses.replace(first[0], value=2.5),
        first[1],
        dataclasses.replace(first[2], value=None),
        dataclasses.replace(first[3], value=9.0),
    ]
    with structlog.testing.capture_logs() as logs:
        await save_rows(session_factory, again)

    changed = [log for log in logs if log["event"] == "eval_live_row_changed"]
    assert [
        (log["log_level"], log["metric"], log["key"], log["old"], log["new"]) for log in changed
    ] == [
        ("warning", "grounding", [str(RUN)], "3.0", None),
        (
            "warning",
            "day_saves_so_far",
            ["live", None, DAY.isoformat(), T.isoformat()],
            "1.5",
            "2.5",
        ),
    ]
    values = [row[6] for row in await _stored(session_factory)]
    assert sorted(value for value in values if isinstance(value, decimal.Decimal)) == [
        decimal.Decimal("2.0"),
        decimal.Decimal("2.5"),
        decimal.Decimal("9.0"),
    ]


async def test_a_judged_row_keeps_the_model_that_judged_it(
    session_factory: SessionFactory,
) -> None:
    await save(
        session_factory,
        tables.AgentRun,
        [agent_run(agent_run_id=RUN, task="station", clock=T)],
    )

    def row(judge: str) -> EvalRow:
        return EvalRow("grounding", "replay", "set-a", 1, {}, agent_run_id=RUN, judged_by=judge)

    await save_rows(session_factory, [row("claude-haiku-5-0")])
    await save_rows(session_factory, [row("claude-haiku-5-5")])

    async with session_factory() as session:
        judges = (await session.execute(sqlalchemy.select(Eval.judged_by))).scalars().all()
    assert judges == ["claude-haiku-5-5"]


async def test_a_days_report_key_row_is_written_with_who_made_the_key(
    session_factory: SessionFactory,
) -> None:
    """report_key: one row a day, the share of reports judged right."""
    key = EvalRow(
        "report_key",
        "replay",
        "set-a",
        0,
        {"reports": [], "missed": []},
        paris_day=DAY,
        judged_by="claude-fable-5-2",
    )

    await save_rows(session_factory, [key])

    async with session_factory() as session:
        stored = (await session.execute(sqlalchemy.select(Eval.metric, Eval.judged_by))).all()
    assert [tuple(row) for row in stored] == [("report_key", "claude-fable-5-2")]
