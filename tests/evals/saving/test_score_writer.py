"""The eval job's writer: the day's running total of riders saved, hour by hour, in `agent.evals`."""

import asyncio
import datetime
import decimal
import sys
import uuid

import pytest
import sqlalchemy

from tests.database.test_agent_tables import agent_run
from tests.evals.forecast import test_accuracy as forecasts
from tests.evals.riders_saved.test_score_days import DAY_STATION, T, _decision, _save_hours
from tests.support.agent_rows import HOUR, SessionFactory, save, save_calendar, station_hour, utc
from velib.agent import tables
from velib.agent.job.run_hour import RunSet
from velib.evals import __main__ as evals_command
from velib.evals.riders_saved import score_days
from velib.evals.saving import job_then_scores, score_writer
from velib.evals.saving.evals_table import Eval
from velib.evals.saving.score_rows import EvalRow
from velib.evals.saving.score_writer import write_scores
from velib.shared.database_tables import Flow, StationHour, StationStatus

NO_RUN_STATION = 99
RUN_SET = RunSet(tables.RunKind.REPLAY, "write-test")
DAY = datetime.date(2026, 12, 2)


async def _build(session_factory: SessionFactory) -> dict[datetime.datetime, uuid.UUID]:
    """The day of the whole-day skip test, with each of its two decisions saved by a run.

    The station sits at 8 of 10 all day, but is full (10) at the end of the hour after
    T+1h. The hour before T has 3 returns; the hour starting at T has too few flow
    marks; the hour starting at T+1h has 4 returns. The agent says remove 1, at T and at
    T+1h. At T a second station has a decision with no saved run (the job's "no run"
    answer, saved as failed). The set also missed an hour the next day; a missed
    hour is not scored, so that day gets no rows.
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
            # One hour past the day: its last hour is final only once a later one is built.
            for step in range(1, 26)
        ],
    )
    runs = {T: uuid.UUID(int=101), T + HOUR: uuid.UUID(int=102)}
    hours, decisions = [], []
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
        decisions.append(
            _decision(
                hour_id,
                DAY_STATION,
                clock=clock,
                agent_run_id=run_id,
                direction="remove_bikes",
                bikes_needed=1,
                deadline_ts=clock,
            )
        )
    decisions.append(
        _decision(
            hours[0]["hour_id"],
            NO_RUN_STATION,
            source=tables.DecisionSource.FAILED,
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
    await save(session_factory, tables.StationDecision, decisions)
    return runs


async def test_every_hour_gets_its_running_total_and_the_whole_day_and_period_their_rows(
    session_factory: SessionFactory,
) -> None:
    await _build(session_factory)

    # No station given: the set's own stations are replayed all the same.
    written = await write_scores(session_factory, RUN_SET, [])

    async with session_factory() as session:
        stored = list(await session.scalars(sqlalchemy.select(Eval)))
    assert len(stored) == len(written) == 24 + 2
    assert {(row.metric, row.run_kind, row.label) for row in stored} == {
        ("day_saves_so_far", "replay", "write-test"),
        ("day_saves", "replay", "write-test"),
        ("period_saves", "replay", "write-test"),
    }
    assert {row.agent_run_id for row in stored} == {None}
    # The day the set ran 2 hours on: the agent scored on those 2 hours.
    (day,) = [row for row in stored if row.metric == "day_saves"]
    assert (day.paris_day, day.value) == (DAY, decimal.Decimal(1))
    assert day.details is not None
    assert day.details["hours"] == 2
    # The agent's alone: code moves no bikes any more.
    assert "code" not in day.details
    assert "stations" not in day.details
    (period,) = [row for row in stored if row.metric == "period_saves"]
    assert period.value == decimal.Decimal(1)
    assert period.details is not None
    assert (period.details["days"], period.details["hours"]) == (1, 2)
    assert not {"code", "days_won", "days_lost", "days_tied"} & period.details.keys()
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


async def test_the_moves_come_from_the_set_s_own_decisions_and_the_period_counts_finished_days(
    session_factory: SessionFactory,
) -> None:
    """Another set moved nothing at the same station and clock, and this set ran one more
    hour on a day not yet over. Neither changes this set's rows."""
    await _build(session_factory)
    alone = {row.metric: row for row in await write_scores(session_factory, RUN_SET, [])}
    # At T+1h: the move that saves riders that day.
    other_id = uuid.uuid4()
    other_hour = _hour({"hour_id": other_id, "clock": T + HOUR, "label": "other-set"})
    late_hour = _hour({"clock": T + 30 * HOUR})
    await save(session_factory, tables.AgentHour, [other_hour, late_hour])
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                other_id,
                DAY_STATION,
                clock=T + HOUR,
                direction=None,
                bikes_needed=0,
                deadline_ts=None,
            )
        ],
    )

    after = {row.metric: row for row in await write_scores(session_factory, RUN_SET, [])}

    for metric in ("day_saves", "period_saves"):
        assert after[metric].value == alone[metric].value == 1
    period = after["period_saves"].details
    assert period is not None
    # The late hour's day isn't over: the period counts the finished day's 2 hours only.
    assert period["hours"] == 2


GAP_STATION = 23


def _gap_hours(rebuilt_returns: int = 4) -> dict[datetime.datetime, dict[str, object]]:
    """GAP_STATION's day, by hour end: 8 of 10 all day, with `rebuilt_returns` returns in
    the hour starting at T+1h."""
    first = utc(12, 1, 23)
    return {
        ts: station_hour(GAP_STATION, ts, bikes=8, docks=2)
        | ({"returns": rebuilt_returns} if ts == T + 2 * HOUR else {})
        for ts in (first + step * HOUR for step in range(25))
    }


async def _save_gap_moves(session_factory: SessionFactory) -> None:
    """Move A, advised at T, removes 3 with a deadline of T+2h; move B, advised at T+1h,
    removes 3 by T+1h. Each is the agent's, saved by a run."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    moves = {T: (uuid.UUID(int=201), T + 2 * HOUR), T + HOUR: (uuid.UUID(int=202), T + HOUR)}
    agent_hours, decisions = [], []
    for clock, (run_id, deadline) in moves.items():
        hour_id = uuid.uuid4()
        agent_hours.append(_hour({"hour_id": hour_id, "clock": clock}))
        decisions.append(
            _decision(
                hour_id,
                GAP_STATION,
                clock=clock,
                agent_run_id=run_id,
                direction="remove_bikes",
                bikes_needed=3,
                deadline_ts=deadline,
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
    await save(session_factory, tables.StationDecision, decisions)


def _so_far(written: list[EvalRow]) -> dict[datetime.datetime | None, float | None]:
    return {row.clock: row.value for row in written if row.metric == "day_saves_so_far"}


async def test_a_running_total_once_written_never_changes_when_later_hours_come_in(
    session_factory: SessionFactory,
) -> None:
    """The reviewer's case. B lands first (T+1h), so it is applied, and A, landing 1 hour
    later, is blocked. With data up to T+3h, the hour starting at T+1h is final (a later
    hour is built) and the total there is 2 (no move turns 2 away, B none), at both
    cut-offs. Taken in clock order, A would block B and that total would be 0.
    """
    await _save_gap_moves(session_factory)
    hours = _gap_hours()
    cut = T + 3 * HOUR
    await _save_hours(session_factory, [hour for ts, hour in hours.items() if ts <= cut])

    before = _so_far(await write_scores(session_factory, RUN_SET, []))
    await _save_hours(session_factory, [hour for ts, hour in hours.items() if ts > cut])
    after = _so_far(await write_scores(session_factory, RUN_SET, []))

    assert before[T + HOUR] == after[T + HOUR] == 2


async def _rebuild(session_factory: SessionFactory, hours: list[dict[str, object]]) -> None:
    """The collector's second build: GAP_STATION's rows of each hour given are replaced."""
    async with session_factory() as session, session.begin():
        for hour in hours:
            ts = hour["ts"]
            assert isinstance(ts, datetime.datetime)
            for model in (StationHour, StationStatus, Flow):
                await session.execute(
                    sqlalchemy.delete(model).where(
                        model.station_id == GAP_STATION, model.ts > ts - HOUR, model.ts <= ts
                    )
                )
    await _save_hours(session_factory, hours)


async def _stored(session_factory: SessionFactory) -> list[Eval]:
    async with session_factory() as session:
        return list(await session.scalars(sqlalchemy.select(Eval)))


async def test_the_newest_hour_is_written_at_its_first_build_and_replaced_after_the_rebuild(
    session_factory: SessionFactory,
) -> None:
    """The collector builds the newest hour, then rebuilds it once (a raw file can land
    late). Here it is first built with no returns, then rebuilt with its real 4. Its
    running total is written at the first build (0), and the write after the rebuild
    replaces it (2) in the same row. No earlier total changes."""
    await _save_gap_moves(session_factory)
    newest = T + 2 * HOUR
    await _save_hours(session_factory, [hour for ts, hour in _gap_hours(0).items() if ts <= newest])
    before = _so_far(await write_scores(session_factory, RUN_SET, []))

    await _rebuild(session_factory, [_gap_hours()[newest]])
    after = _so_far(await write_scores(session_factory, RUN_SET, []))

    assert max(clock for clock in before if clock is not None) == newest - HOUR
    assert before[newest - HOUR] == 0
    assert after[newest - HOUR] == 2
    assert {clock: after[clock] for clock in before if clock != newest - HOUR} == {
        clock: value for clock, value in before.items() if clock != newest - HOUR
    }
    stored = [
        row
        for row in await _stored(session_factory)
        if row.metric == "day_saves_so_far" and row.clock == newest - HOUR
    ]
    assert [row.value for row in stored] == [2]


async def test_an_hour_unfit_at_its_first_build_writes_nothing_until_the_rebuild(
    session_factory: SessionFactory,
) -> None:
    """The newest hour, ending T+3h, first comes in with a flow mark missing: unfit. Its
    running total is not written then (no total over a skipped hour). The rebuild
    brings the missing mark, and the write after it is the first one for that hour."""
    await _save_gap_moves(session_factory)
    newest = T + 3 * HOUR
    hours = _gap_hours()
    await _save_hours(
        session_factory,
        [
            hour | ({"flow_marks": 3} if ts == newest else {})
            for ts, hour in hours.items()
            if ts <= newest
        ],
    )
    first = await write_scores(session_factory, RUN_SET, [])

    assert max(clock for clock in _so_far(first) if clock is not None) == newest - 2 * HOUR

    await _rebuild(session_factory, [hours[newest]])
    second = await write_scores(session_factory, RUN_SET, [])

    assert newest - HOUR in _so_far(second)


OTHER_STATION = 24


async def test_a_replayed_station_with_no_decision_unfit_at_first_build_holds_the_total(
    session_factory: SessionFactory,
) -> None:
    """The day total sums every replayed station, most of which have no decision. One
    such station's newest hour is first built unfit: that hour's total waits for the
    rebuild, even though the station with the moves is fit."""
    await _save_gap_moves(session_factory)
    newest = T + 3 * HOUR
    await _save_hours(session_factory, [hour for ts, hour in _gap_hours().items() if ts <= newest])
    await _save_hours(
        session_factory,
        [
            hour | {"station_id": OTHER_STATION} | ({"flow_marks": 3} if ts == newest else {})
            for ts, hour in _gap_hours().items()
            if ts <= newest
        ],
    )
    written = await write_scores(session_factory, RUN_SET, [OTHER_STATION])

    assert max(clock for clock in _so_far(written) if clock is not None) == newest - 2 * HOUR


async def test_an_hour_is_unfit_by_its_quarters_not_its_hourly_row(
    session_factory: SessionFactory,
) -> None:
    """The main estimate plays 15-minute slices. The newest hour's hourly row is whole,
    but one of its quarters has no status row: that hour's running total waits."""
    await _save_gap_moves(session_factory)
    newest = T + 3 * HOUR
    await _save_hours(session_factory, [hour for ts, hour in _gap_hours().items() if ts <= newest])
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.delete(StationStatus).where(
                StationStatus.station_id == GAP_STATION, StationStatus.ts == newest - HOUR / 2
            )
        )
    written = await write_scores(session_factory, RUN_SET, [])

    assert max(clock for clock in _so_far(written) if clock is not None) == newest - 2 * HOUR


async def test_an_hour_still_unfit_after_the_rebuild_is_written_once_a_later_hour_is_built(
    session_factory: SessionFactory,
) -> None:
    """An hour that stays unfit is final once a later hour is built: its running total is
    then written, with nothing added for the hour left out."""
    await _save_gap_moves(session_factory)
    newest = T + 3 * HOUR
    hours = _gap_hours()
    await _save_hours(
        session_factory,
        [
            hour | ({"flow_marks": 3} if ts == newest else {})
            for ts, hour in hours.items()
            if ts <= newest
        ],
    )
    first = _so_far(await write_scores(session_factory, RUN_SET, []))
    await _save_hours(session_factory, [hours[newest + HOUR]])
    written = _so_far(await write_scores(session_factory, RUN_SET, []))

    assert newest - HOUR not in first
    assert written[newest - HOUR] == written[newest - 2 * HOUR]


async def test_nothing_is_written_before_its_hours_are_in(
    session_factory: SessionFactory,
) -> None:
    """With data up to T+3h, the running totals stop one hour short of the newest: the
    station with no saved run has no hourly rows, so its newest hour is unfit and that
    hour's total waits for the rebuild."""
    await _build(session_factory)
    known_until = T + 3 * HOUR
    async with session_factory() as session, session.begin():
        for model, ts in ((StationHour, StationHour.ts), (StationStatus, StationStatus.ts)):
            await session.execute(sqlalchemy.delete(model).where(ts > known_until))
        await session.execute(sqlalchemy.delete(Flow).where(Flow.ts > known_until))

    written = await write_scores(session_factory, RUN_SET, [])

    clocks = sorted(row.clock for row in written if row.clock is not None)
    first = utc(12, 1, 23)
    assert clocks == [first + n * HOUR for n in range(int((known_until - first) / HOUR) - 1)]
    # The day's last hour isn't in: no whole-day row, and so no period row either.
    assert {row.metric for row in written} == {"day_saves_so_far"}


async def test_the_command_writes_every_run_set_with_a_finished_hour(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _build(session_factory)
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
    assert set(await score_writer.run_sets(session_factory)) == {
        RUN_SET,
        RunSet(tables.RunKind.LIVE, None),
    }

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [DAY_STATION])
    await asyncio.to_thread(evals_command.main, ["--write-scores"])

    async with session_factory() as session:
        stored = list(await session.scalars(sqlalchemy.select(Eval)))
    assert {(row.metric, row.run_kind, row.label) for row in stored} == {
        (metric, run_kind, label)
        for metric in ("day_saves_so_far", "day_saves", "period_saves")
        for run_kind, label in (("replay", "write-test"), ("live", None))
    }
    # Live's day has no saved run: no move all day, so its running total stays 0.
    live = [row.value for row in stored if row.run_kind == "live"]
    assert len(live) == 24 + 2
    assert set(live) == {0}


async def test_the_command_writes_only_the_live_set_when_asked(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The live schedule scores the live set alone: a replay set in the same database
    gets no row, and every live hour so far is written (a missed run is caught up)."""
    await _build(session_factory)
    live: dict[str, object] = {"run_kind": tables.RunKind.LIVE, "label": None}
    await save(session_factory, tables.AgentHour, [_hour(live | {"clock": T + 3 * HOUR})])

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [DAY_STATION])
    # No run waits to be judged, so no client is made and no key is read.
    made: list[int] = []
    monkeypatch.setattr(evals_command, "make_asker", lambda: made.append(1))
    refused = None
    try:
        await asyncio.to_thread(evals_command.main, ["--write-scores", "--live"])
    except SystemExit as stopped:
        refused = stopped.code
    assert (refused, made) == (None, [])

    async with session_factory() as session:
        stored = list(await session.scalars(sqlalchemy.select(Eval)))
    assert {row.run_kind for row in stored} == {"live"}
    assert len(stored) == 24 + 2


async def test_the_command_writes_only_the_replay_label_when_asked(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A development day on the live database: no live row, and no other label's, is written."""
    await _build(session_factory)
    live: dict[str, object] = {"run_kind": tables.RunKind.LIVE, "label": None}
    other: dict[str, object] = {"label": "another-day"}
    for run_set in (live, other):
        await save(session_factory, tables.AgentHour, [_hour(run_set | {"clock": T + 3 * HOUR})])
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [DAY_STATION])

    command = ["--write-scores", "--label", str(RUN_SET.label)]
    await asyncio.to_thread(evals_command.main, command)

    async with session_factory() as session:
        stored = list(await session.scalars(sqlalchemy.select(Eval)))
    assert {(row.run_kind, row.label) for row in stored} == {("replay", RUN_SET.label)}


async def test_the_pods_last_step_writes_the_live_running_totals_and_logs_it(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """The agent job's pod end to end, the agent stood in for: the real writer command
    runs as the pod's second process, writes the live set's running totals, and says so."""
    await _build(session_factory)
    live: dict[str, object] = {"run_kind": tables.RunKind.LIVE, "label": None}
    await save(session_factory, tables.AgentHour, [_hour(live | {"clock": T + 3 * HOUR})])
    monkeypatch.setenv("DATABASE_URL", database_url)

    # On the main thread, as in the pod: the wrapper sets a SIGTERM handler. The writer is
    # its own process, so blocking the test's event loop here holds nothing up.
    code = job_then_scores.run(
        [sys.executable, "-c", "pass"],
        [sys.executable, *job_then_scores.WRITER],
        job_then_scores.WRITER_SECONDS,
    )

    assert code == 0
    printed = capfd.readouterr().out
    assert "eval_scores_written" in printed
    assert "eval_scores_failed" not in printed
    stored = await _stored(session_factory)
    assert {(row.metric, row.run_kind) for row in stored} == {("day_saves_so_far", "live")}
    assert len(stored) == 24


LIVE_SET = RunSet(tables.RunKind.LIVE, None)


async def _save_move(
    session_factory: SessionFactory,
    run_set: RunSet,
    clock: datetime.datetime,
    *,
    bikes: int,
) -> None:
    """One hour of `run_set` at `clock`, where the agent at GAP_STATION removes `bikes` now."""
    hour_id, run_id = uuid.uuid4(), uuid.uuid4()
    await save(
        session_factory,
        tables.AgentRun,
        [
            agent_run(
                agent_run_id=run_id,
                task="station",
                clock=clock,
                station_id=GAP_STATION,
                run_kind=run_set.run_kind,
                label=run_set.label,
            )
        ],
    )
    hour = {"hour_id": hour_id, "clock": clock, "run_kind": run_set.run_kind}
    await save(session_factory, tables.AgentHour, [_hour(hour | {"label": run_set.label})])
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                GAP_STATION,
                clock=clock,
                agent_run_id=run_id,
                direction="remove_bikes" if bikes else None,
                bikes_needed=bikes,
                deadline_ts=clock if bikes else None,
            )
        ],
    )


def _day_saves(written: list[EvalRow]) -> tuple[float | None, int]:
    """The written day_saves row's riders saved and hours run."""
    (day,) = [row for row in written if row.metric == "day_saves"]
    assert day.details is not None
    return day.value, day.details["hours"]


# A past set: the live week's day, run afterwards up to where the live job started.
PAST_SET = RunSet(tables.RunKind.REPLAY, "past-2026-12-02")


async def _past_and_live_day(
    session_factory: SessionFactory, *, past_at: datetime.datetime = T, live_bikes: int = 3
) -> None:
    """GAP_STATION's day, with a move of the past set at `past_at` (remove 3 now) and a
    live move at T+1h (remove `live_bikes` now)."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    await _save_hours(session_factory, list(_gap_hours().values()))
    await _save_move(session_factory, PAST_SET, past_at, bikes=3)
    await _save_move(session_factory, LIVE_SET, T + HOUR, bikes=live_bikes)


def _day_rows(
    stored: list[Eval],
) -> dict[tuple[str, str | None], tuple[decimal.Decimal | None, int]]:
    """Each set's stored day_saves row: riders saved and hours run."""
    found: dict[tuple[str, str | None], tuple[decimal.Decimal | None, int]] = {}
    for row in stored:
        if row.metric == "day_saves":
            assert row.details is not None
            found[row.run_kind, row.label] = (row.value, row.details["hours"])
    return found


async def test_a_past_set_s_day_is_one_world_with_the_live_hours_not_two_halves_added_up(
    session_factory: SessionFactory,
) -> None:
    """The past set removes 3 at T; the live set removes 3 at T+1h. Alone, each saves the 2
    riders the 4 returns at T+1h would turn away. In one world, the past move lands first
    and the live one, an hour later, is never made (`GAP_HOURS`): 2 in all, not 4. This is
    the write `velib.evals.days` makes after a past day's last hour."""
    await _past_and_live_day(session_factory)

    live_alone = _day_saves(await write_scores(session_factory, LIVE_SET, []))
    joint = await write_scores(session_factory, PAST_SET, [])

    assert live_alone == (2, 1)
    assert _day_saves(joint) == (2, 2)
    assert {(row.run_kind, row.label) for row in joint} == {("replay", PAST_SET.label)}
    # The live set's own rows stay its own.
    assert _day_rows(await _stored(session_factory))["live", None] == (2, 1)


async def test_another_replay_set_on_a_day_with_live_hours_is_scored_alone(
    session_factory: SessionFactory,
) -> None:
    """A development set is never joined with the live hours, even on a day they share:
    joined, it would count the live hour too."""
    await _past_and_live_day(session_factory)
    await _save_move(session_factory, RUN_SET, T, bikes=3)

    assert _day_saves(await write_scores(session_factory, RUN_SET, [])) == (2, 1)


async def test_a_live_decision_wins_the_past_set_s_station_and_clock(
    session_factory: SessionFactory,
) -> None:
    """Both sets ran T+1h: the past set removed 3, the live set moved nothing. The live
    decision is the one played, so the day saves nothing."""
    await _past_and_live_day(session_factory, past_at=T + HOUR, live_bikes=0)

    assert _day_saves(await write_scores(session_factory, PAST_SET, [])) == (0, 1)


async def test_a_past_set_joins_only_the_live_hours_of_its_own_days(
    session_factory: SessionFactory,
) -> None:
    """A live hour the next day is not part of the past set's day."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    await _save_hours(session_factory, list(_gap_hours().values()))
    await _save_move(session_factory, PAST_SET, T, bikes=3)
    await _save_move(session_factory, LIVE_SET, T + 24 * HOUR, bikes=3)

    joint = await write_scores(session_factory, PAST_SET, [])

    assert _day_saves(joint) == (2, 1)
    assert {row.paris_day for row in joint if row.metric == "day_saves"} == {DAY}


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(["--write-scores", "--label", "past-2026-12-02"], id="one label"),
        pytest.param(["--write-scores"], id="every set"),
    ],
)
async def test_every_command_write_of_a_past_set_gives_the_joint_rows(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    await _past_and_live_day(session_factory)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [GAP_STATION])

    await asyncio.to_thread(evals_command.main, command)

    assert _day_rows(await _stored(session_factory))["replay", PAST_SET.label] == (2, 2)


async def test_the_hourly_live_write_scores_the_live_set_alone_beside_a_past_set(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _past_and_live_day(session_factory)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [GAP_STATION])
    monkeypatch.setattr(evals_command.judges, "judge_set", _judged_nothing)

    await asyncio.to_thread(evals_command.main, ["--write-scores", "--live"])

    stored = await _stored(session_factory)
    assert {row.run_kind for row in stored} == {"live"}
    assert _day_rows(stored) == {("live", None): (2, 1)}


async def _judged_nothing(*_args: object, **_kwargs: object) -> int:
    """The judges, standing in: nothing to judge, no client made."""
    return 0


@pytest.mark.parametrize(
    "arguments",
    [
        ["--label", "x", "--out", "/nowhere", "--live"],
        ["--write-scores", "--live", "--label", "x"],
        ["--write-scores", "--judge", "--label", "x"],
        ["--label", "x", "--forecast-days", "2026-12-08", "2026-12-08", "--out", "/nowhere"],
        ["--out", "/nowhere"],
    ],
)
def test_options_that_do_not_go_together_are_refused(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        evals_command.main(arguments)
    assert stopped.value.code == 2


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


async def test_each_set_gets_its_forecast_accuracy_with_its_first_and_last_day(
    session_factory: SessionFactory,
) -> None:
    """The replay set ran at the forecast test's clock, the live set at a live-week clock
    with a forecast made live. Each set's accuracy row reads its own forecasts only, and
    names the Paris days they cover."""
    live_clock = utc(12, 15, 8)
    await forecasts._build(session_factory)
    await save_calendar(session_factory, datetime.date(2026, 12, 12), 5)  # the live week's usual
    await forecasts._build(session_factory, clocks=[live_clock], run_kind=tables.RunKind.LIVE)
    live: dict[str, object] = {"run_kind": tables.RunKind.LIVE, "label": None}
    await save(
        session_factory,
        tables.AgentHour,
        [_hour({"clock": forecasts.T}), _hour(live | {"clock": live_clock})],
    )

    for run_set in (RUN_SET, RunSet(tables.RunKind.LIVE, None)):
        await write_scores(session_factory, run_set, [forecasts.STATION])

    async with session_factory() as session:
        stored = {
            (row.run_kind, row.label): row
            for row in await session.scalars(
                sqlalchemy.select(Eval).where(
                    Eval.metric == "forecast_accuracy", Eval.paris_day.is_(None)
                )
            )
        }
    assert set(stored) == {("replay", "write-test"), ("live", None)}
    replay_day = forecasts.T.astimezone(score_days.PARIS).date().isoformat()
    for key, day in ((("replay", "write-test"), replay_day), (("live", None), "2026-12-15")):
        row = stored[key]
        assert row.value is None
        assert row.details is not None
        # The forecast made 1 hour ahead, with its range at each level and the real number.
        clock = {"replay": forecasts.T, "live": live_clock}[key[0]].isoformat()
        assert row.details["ranges"] == {
            "bikes": [[forecasts.STATION, clock, 2, 4, 4, 4, 4, 4, 4]],
            "pickups": [[forecasts.STATION, clock, 0, 0, 0, 0, 0, 0, 0]],
            "returns": [[forecasts.STATION, clock, 0, 0, 0, 0, 0, 0, 0]],
        }
        # Timestral's 4 against a real 2: a miss of 2 at every step; one day.
        assert row.details["bikes"]["1"]["timestral"] == 2
        assert (row.details["days"], row.details["first_day"], row.details["last_day"]) == (
            1,
            day,
            day,
        )


@pytest.mark.parametrize("kind", [tables.RunKind.LIVE, tables.RunKind.REPLAY])
async def test_each_paris_day_gets_its_own_accuracy_row_beside_the_sets(
    session_factory: SessionFactory, kind: tables.RunKind
) -> None:
    """The page shows one day of the live week, so a day's row holds that day's forecasts
    only. 23:00 UTC is already the next day in Paris: it starts 15 December here, and is
    all there is of 17 December. The 18th has run but its next 3 hours aren't built, as
    every night after midnight, so it gets no row."""
    clocks = [utc(12, 14, 23), utc(12, 15, 8), utc(12, 15, 23), utc(12, 16, 8), utc(12, 16, 23)]
    not_ready = utc(12, 17, 23)
    await save_calendar(session_factory, datetime.date(2026, 12, 12), 6)
    await forecasts._build(session_factory, clocks=clocks, run_kind=kind)
    run_set = RunSet(kind, None if kind == tables.RunKind.LIVE else "write-test")
    hours = [
        _hour({"clock": clock, "run_kind": kind, "label": run_set.label})
        for clock in [*clocks, not_ready]
    ]
    await save(session_factory, tables.AgentHour, hours)

    await write_scores(session_factory, run_set, [forecasts.STATION])

    async with session_factory() as session:
        rows = await session.scalars(
            sqlalchemy.select(Eval).where(Eval.metric == "forecast_accuracy")
        )
        found = {
            row.paris_day: (
                row.details["days"],
                row.details["first_day"],
                row.details["last_day"],
                [hour[1] for hour in row.details["ranges"]["bikes"]],
            )
            for row in rows
            if row.details is not None
        }
    made = [clock.isoformat() for clock in clocks]
    last = {tables.RunKind.LIVE: "2026-12-18", tables.RunKind.REPLAY: "2026-12-17"}[kind]
    assert found == {
        None: (3, "2026-12-15", last, made),
        datetime.date(2026, 12, 15): (1, "2026-12-15", "2026-12-15", made[:2]),
        datetime.date(2026, 12, 16): (1, "2026-12-16", "2026-12-16", made[2:4]),
        datetime.date(2026, 12, 17): (1, "2026-12-17", "2026-12-17", made[4:]),
    }


async def test_a_replay_sets_accuracy_counts_ready_clocks_only_and_names_their_first_and_last_day(
    session_factory: SessionFactory,
) -> None:
    """Two clocks a day apart have their 3 hours built; a clock two days later has none yet,
    so it isn't scored and its day isn't named."""
    next_day = forecasts.T + datetime.timedelta(days=1)
    not_ready = forecasts.T + datetime.timedelta(days=2)
    await forecasts._build(session_factory, clocks=[forecasts.T, next_day])
    await save(
        session_factory,
        tables.AgentHour,
        [_hour({"clock": clock}) for clock in (forecasts.T, next_day, not_ready)],
    )

    await write_scores(session_factory, RUN_SET, [forecasts.STATION])

    async with session_factory() as session:
        row = await session.scalar(
            sqlalchemy.select(Eval).where(
                Eval.metric == "forecast_accuracy", Eval.paris_day.is_(None)
            )
        )
    assert row is not None
    assert row.details is not None
    first = forecasts.T.astimezone(score_days.PARIS).date()
    assert (row.details["days"], row.details["first_day"], row.details["last_day"]) == (
        2,
        first.isoformat(),
        (first + datetime.timedelta(days=1)).isoformat(),
    )
