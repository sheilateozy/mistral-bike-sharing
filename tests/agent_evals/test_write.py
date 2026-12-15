"""The eval job's writer: every saved run's card score and the day's running total, in `agent.evals`."""

import asyncio
import datetime
import decimal
import uuid

import pytest
import sqlalchemy

from tests.agent_evals.test_score import DAY_STATION, T, _decision, _need, _save_hours
from tests.agent_rows import HOUR, SessionFactory, save, save_calendar, station_hour, utc
from tests.test_agent_tables import agent_run
from velib.agent import tables
from velib.agent.evals import __main__ as evals_command
from velib.agent.evals import write
from velib.agent.evals.eval_rows import EvalRow
from velib.agent.evals.table import Eval
from velib.agent.evals.write import write_scores
from velib.agent.job.run import RunSet
from velib.models import Flow, StationHour, StationStatus

NO_RUN_STATION = 99
RUN_SET = RunSet(tables.RunKind.REPLAY, "write-test")
DAY = datetime.date(2026, 12, 2)


async def _build(session_factory: SessionFactory) -> dict[datetime.datetime, uuid.UUID]:
    """The day of the whole-day skip test, with each of its two decisions saved by a run.

    The station sits at 8 of 10 all day, but is full (10) at the end of the hour after
    T+1h. The hour before T has 3 returns; the hour starting at T has too few flow
    marks; the hour starting at T+1h has 4 returns. Code says remove 4 and the agent
    remove 1, at T and at T+1h. At T a second station has a decision with no saved run
    (the job's "no run" answer): it gets no card. The set also missed an hour the next
    day; a missed hour is not scored, so that day gets no rows.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    first = utc(12, 1, 23)
    special = {
        T: {"returns": 3},
        T + HOUR: {"returns": 5, "flow_marks": 3},
        T + 2 * HOUR: {"returns": 4, "bikes": 10, "docks": 0},
    }
    await _save_hours(
        session_factory,
        [
            station_hour(DAY_STATION, first + step * HOUR, bikes=8, docks=2)
            | special.get(first + step * HOUR, {})
            for step in range(1, 25)
        ],
    )
    runs = {T: uuid.UUID(int=101), T + HOUR: uuid.UUID(int=102)}
    hours, needs, decisions = [], [], []
    for clock, run_id in runs.items():
        hour_id = uuid.uuid4()
        hours.append(
            {
                "hour_id": hour_id,
                "clock": clock,
                "run_kind": RUN_SET.run_kind,
                "label": RUN_SET.label,
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": clock,
                "finished_at": clock,
            }
        )
        move = {"direction": "remove_bikes", "deadline_ts": clock}
        needs.append(_need(hour_id, DAY_STATION, 1, clock=clock, bikes_needed=4, **move))
        decisions.append(
            _decision(
                hour_id,
                DAY_STATION,
                clock=clock,
                agent_run_id=run_id,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.CHANGE,
                bikes_needed=1,
                **move,
            )
        )
    decisions.append(
        _decision(
            hours[0]["hour_id"],
            NO_RUN_STATION,
            source=tables.DecisionSource.FALLBACK,
            decision=None,
            on_need_list=False,
            direction=None,
            bikes_needed=0,
            deadline_ts=None,
        )
    )
    await save(
        session_factory,
        tables.AgentRun,
        [
            agent_run(
                agent_run_id=run_id,
                task="station",
                clock=clock,
                station_id=DAY_STATION,
                run_kind=RUN_SET.run_kind,
                label=RUN_SET.label,
            )
            for clock, run_id in runs.items()
        ],
    )
    missed = _hour(
        {"clock": T + 24 * HOUR, "status": tables.HourStatus.MISSED, "why": "no forecast"}
    )
    await save(session_factory, tables.AgentHour, [*hours, missed])
    await save(session_factory, tables.Need, needs)
    await save(session_factory, tables.StationDecision, decisions)
    return runs


async def test_every_saved_run_gets_its_card_and_every_hour_its_running_total(
    session_factory: SessionFactory,
) -> None:
    runs = await _build(session_factory)

    # No station given: the set's own stations are replayed all the same.
    written = await write_scores(session_factory, RUN_SET, [])

    async with session_factory() as session:
        stored = list(await session.scalars(sqlalchemy.select(Eval)))
    assert len(stored) == len(written) == 2 + 24
    assert {(row.run_kind, row.label) for row in stored} == {("replay", "write-test")}
    cards = {row.agent_run_id: row for row in stored if row.metric == "move_saves"}
    # T: the hour starting at T has too few flow marks, so the 3 hours are left out.
    # The full count at the end of hour 2 is still the real trouble, dated at that
    # hour's end since no quarter of it shows full minutes.
    assert (cards[runs[T]].value, cards[runs[T]].details) == (
        None,
        {"outcome": "full", "outcome_at": (T + 2 * HOUR).isoformat(), "unscored": "few_flow_marks"},
    )
    # T+1h: from 8, 4 returns in the first hour turn 2 away with no move; removing 1
    # turns 1 away: 1 saved (code's 4 would save 2). The fill at the end of that hour
    # is its trouble.
    assert (cards[runs[T + HOUR]].value, cards[runs[T + HOUR]].details) == (
        decimal.Decimal(1),
        {"outcome": "full", "outcome_at": (T + 2 * HOUR).isoformat(), "unscored": None},
    )
    so_far = {
        row.clock: row.value
        for row in stored
        if row.metric == "day_saves_so_far" and row.paris_day == DAY
    }
    assert len(so_far) == 24
    # Keyed by the hour's start; the move at T+1h saves 1 in the hour it is applied.
    assert {clock: value for clock, value in so_far.items() if value} == {
        clock: decimal.Decimal(1) for clock in so_far if clock is not None and clock >= T + HOUR
    }


GAP_STATION = 23


async def test_a_running_total_once_written_never_changes_when_later_hours_come_in(
    session_factory: SessionFactory,
) -> None:
    """The reviewer's case. The station sits at 8 of 10; the hour starting at T+1h has 4
    returns. Move A, advised at T, removes 3 with a deadline of T+2h; move B, advised at
    T+1h, removes 3 by T+1h. B lands first, so it is applied, and A, landing 1 hour later,
    is blocked. With data only up to T+2h, A's hour isn't in, so B is applied too: the
    total at T+1h is 2 (no move turns 2 away, B none) at both cut-offs. Taken in clock
    order, A would block B once its hour came in, and that total would drop to 0.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    first = utc(12, 1, 23)
    cut = T + 2 * HOUR
    hours = {
        ts: station_hour(GAP_STATION, ts, bikes=8, docks=2)
        | ({"returns": 4} if ts == T + 2 * HOUR else {})
        for ts in (first + step * HOUR for step in range(25))
    }
    await _save_hours(session_factory, [hour for ts, hour in hours.items() if ts <= cut])
    moves = {T: (uuid.UUID(int=201), T + 2 * HOUR), T + HOUR: (uuid.UUID(int=202), T + HOUR)}
    agent_hours, needs, decisions = [], [], []
    for clock, (run_id, deadline) in moves.items():
        hour_id = uuid.uuid4()
        agent_hours.append(_hour({"hour_id": hour_id, "clock": clock}))
        move = {"direction": "remove_bikes", "deadline_ts": deadline}
        needs.append(_need(hour_id, GAP_STATION, 1, clock=clock, bikes_needed=3, **move))
        decisions.append(
            _decision(
                hour_id,
                GAP_STATION,
                clock=clock,
                agent_run_id=run_id,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.CHANGE,
                bikes_needed=3,
                **move,
            )
        )
    await save(
        session_factory,
        tables.AgentRun,
        [
            agent_run(
                agent_run_id=run_id,
                task="station",
                clock=clock,
                station_id=GAP_STATION,
                run_kind=RUN_SET.run_kind,
                label=RUN_SET.label,
            )
            for clock, (run_id, _) in moves.items()
        ],
    )
    await save(session_factory, tables.AgentHour, agent_hours)
    await save(session_factory, tables.Need, needs)
    await save(session_factory, tables.StationDecision, decisions)

    def at_b(written: list[EvalRow]) -> float | None:
        return next(
            row.value
            for row in written
            if row.metric == "day_saves_so_far" and row.clock == T + HOUR
        )

    before = at_b(await write_scores(session_factory, RUN_SET, []))
    await _save_hours(session_factory, [hour for ts, hour in hours.items() if ts > cut])
    after = at_b(await write_scores(session_factory, RUN_SET, []))

    assert before == after == 2


async def test_nothing_is_written_before_its_hours_are_in(
    session_factory: SessionFactory,
) -> None:
    """With the station's data only up to T+3h, the run at T has its 3 hours, just: it gets
    its card. The run at T+1h doesn't yet. The running totals stop at the last hour in."""
    runs = await _build(session_factory)
    known_until = T + 3 * HOUR
    async with session_factory() as session, session.begin():
        for model, ts in ((StationHour, StationHour.ts), (StationStatus, StationStatus.ts)):
            await session.execute(sqlalchemy.delete(model).where(ts > known_until))
        await session.execute(sqlalchemy.delete(Flow).where(Flow.ts > known_until))

    written = await write_scores(session_factory, RUN_SET, [])

    assert {row.agent_run_id for row in written} - {None} == {runs[T]}
    clocks = sorted(row.clock for row in written if row.clock is not None)
    first = utc(12, 1, 23)
    assert clocks == [first + n * HOUR for n in range(int((known_until - first) / HOUR))]


async def test_the_command_writes_every_run_set_with_a_finished_hour(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = await _build(session_factory)
    other: dict[str, object] = {
        "run_kind": tables.RunKind.LIVE,
        "label": None,
        "forecast_run_id": None,
    }
    missed: dict[str, object] = {"status": tables.HourStatus.MISSED, "why": "no forecast"}
    await save(
        session_factory,
        tables.AgentHour,
        [
            hour | {"hour_id": uuid.uuid4(), "clock": T + 3 * HOUR}
            for hour in (
                _hour(other),  # live, with no decision: a set with nothing to score
                _hour({"label": "never-finished"} | missed),
            )
        ],
    )
    assert set(await write.run_sets(session_factory)) == {
        RUN_SET,
        RunSet(tables.RunKind.LIVE, None),
    }

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [DAY_STATION])
    await asyncio.to_thread(evals_command.main, ["--write-scores"])

    async with session_factory() as session:
        stored = list(await session.scalars(sqlalchemy.select(Eval)))
    assert {row.agent_run_id for row in stored if row.metric == "move_saves"} == set(runs.values())
    # Live's day has no saved run: no move all day, so its running total stays 0.
    live = [row.value for row in stored if row.run_kind == "live"]
    assert len(live) == 24
    assert set(live) == {0}


def _hour(changed: dict[str, object]) -> dict[str, object]:
    """A finished hour of the test's run set at T, with `changed` set."""
    return {
        "hour_id": uuid.uuid4(),
        "clock": T,
        "run_kind": RUN_SET.run_kind,
        "label": RUN_SET.label,
        "status": tables.HourStatus.OK,
        "why": None,
        "forecast_run_id": None,
        "started_at": T,
        "finished_at": T,
    } | changed
