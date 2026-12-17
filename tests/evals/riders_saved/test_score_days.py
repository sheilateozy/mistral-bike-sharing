"""The scoring command end to end: saved agent hours in a real Postgres in, results files out.

The world, at clock T = 2 Dec 2026 08:00 UTC (a Wednesday, 09:00 in Paris):

- FILLS (8 of 10 docks): riders of the next 3 hours (pick-ups, returns) are (1, 4),
  (0, 3), (5, 0). The agent removes 4 now. A truck took 5 bikes away in hour 2.
  Played by hand: no move turns 4 away (no dock), the agent 0.
- EMPTY (0 of 12): hour 1 has 1 pick-up and 2 returns counted, but the station was
  empty for 30 minutes, and its usual pick-ups at that hour are 6 an hour (12 seen over
  120 served minutes on the two days before), so 3 more riders wanted a bike. Riders:
  (4, 2), (1, 1), (0, 0). The agent adds 1 now. No move: 2 no bike; the agent 1. With
  no estimate of hidden riders, hour 1 is (1, 2) and nobody is turned away either way.
- BROKEN (5 of 10): the agent's run failed, so no bikes move. Hour 2 has only 3 of
  its 4 flow rows, so it is not scored.
- DEAD (0 of 10): dead all 3 hours and "empty" all 60 minutes of each, with the same
  usual rate as EMPTY. A dead station's riders aren't counted, so both sides turn
  away 0 (not 18 hidden pick-ups). The agent adds 2 now.
- WRONG (5 of 10): its count falls to 0 by the end of hour 2 with no riders counted,
  so nobody is turned away. No decision was saved.
- LATE (5 of 10): no riders counted. No decision was saved.

Each hour also has its four 15-minute rows, with all of the hour's riders in its last
quarter, so the 15-minute replay (the main one) and the hourly one agree on this world.
"""

import asyncio
import csv
import datetime
import json
import pathlib
import threading
import uuid
from typing import Any, cast

import pytest
import sqlalchemy

from tests.support.agent_rows import (
    HOUR,
    SessionFactory,
    save,
    save_calendar,
    station_hour,
    station_status,
    utc,
)
from velib.agent import tables
from velib.evals import __main__ as evals_command
from velib.evals.riders_saved import score_days
from velib.evals.riders_saved.replay_riders import Move
from velib.evals.riders_saved.score_days import _applied, score_label
from velib.shared.database_tables import Base, Flow, Station, StationHour, StationStatus

T = utc(12, 2, 8)
FILLS, EMPTY, BROKEN, DEAD, WRONG, LATE = 11, 12, 13, 14, 15, 16
STATIONS = (FILLS, EMPTY, BROKEN, DEAD, WRONG, LATE)
LABEL = "eval-test"
QUARTER = datetime.timedelta(minutes=15)


def _quarters(hour: dict[str, object]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """The four 15-minute status rows and the flow rows of one `station_hourly` row.

    All riders and van moves go in the last quarter. Minutes empty and full fill the
    quarters from the last one back. The hour's missing flow rows are its first ones.
    """
    status, flows = [], []
    station_id, end = cast("int", hour["station_id"]), cast("datetime.datetime", hour["ts"])
    empty, full = cast("int", hour["readings_empty"]), cast("int", hour["readings_full"])
    for back in range(4):
        ts = end - back * QUARTER
        status.append(
            station_status(
                station_id,
                ts,
                bikes=hour["bikes"],
                docks=hour["docks"],
                readings_got=15,
                readings_empty=min(15, max(0, empty - 15 * back)),
                readings_full=min(15, max(0, full - 15 * back)),
                is_dead=hour["is_dead"],
            )
        )
        if back < cast("int", hour["flow_marks"]):
            last = back == 0
            flows.append(
                {
                    "station_id": station_id,
                    "ts": ts,
                    **{
                        key: hour[key] if last else 0
                        for key in ("pickups", "returns", "truck_in", "truck_out")
                    },
                    "steps": 15,
                }
            )
    return status, flows


async def _save_hours(session_factory: SessionFactory, hours: list[dict[str, object]]) -> None:
    """Save hourly rows and the 15-minute rows they are made of."""
    await save(session_factory, StationHour, hours)
    quarters = [_quarters(hour) for hour in hours]
    await save(session_factory, StationStatus, [row for status, _ in quarters for row in status])
    await save(session_factory, Flow, [row for _, flows in quarters for row in flows])


def _decision(hour_id: uuid.UUID, station_id: int, **made: object) -> dict[str, object]:
    """An agent's `agent.decisions` row at clock T; `made` sets the move (or the source)."""
    return {
        "hour_id": hour_id,
        "clock": T,
        "station_id": station_id,
        "agent_run_id": None,
        "on_need_list": True,
        "anomaly_fired": False,
        "source": tables.DecisionSource.AGENT,
        "decision": None,
        "by_when": None,
        "reason": None,
        "reports": [],
        "saved_at": T,
    } | made


async def _build(session_factory: SessionFactory) -> None:
    """Save the world of the module docstring: calendar, hourly rows and one agent hour."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    await save(
        session_factory,
        Station,
        [
            {
                "station_id": station_id,
                "station_code": str(station_id),
                "name": f"S{station_id}",
                "latitude": 48.85,
                "longitude": 2.35,
                "capacity": 12,
                "listed_at": T,
            }
            for station_id in STATIONS
        ],
    )
    hours = [
        # Clock rows: the count each station starts from. `docks` is free docks.
        station_hour(FILLS, T, bikes=8, docks=2),
        station_hour(EMPTY, T, bikes=0, docks=12, readings_empty=60),
        station_hour(BROKEN, T, bikes=5, docks=5),
        # FILLS: full at the end of hour 1, which is real trouble caught in time.
        station_hour(FILLS, T + HOUR, pickups=1, returns=4, bikes=10, docks=0),
        station_hour(FILLS, T + 2 * HOUR, returns=3, truck_out=5, bikes=8, docks=2),
        station_hour(FILLS, T + 3 * HOUR, pickups=5, bikes=3, docks=7),
        station_hour(EMPTY, T + HOUR, pickups=1, returns=2, readings_empty=30, bikes=1, docks=11),
        station_hour(EMPTY, T + 2 * HOUR, pickups=1, returns=1, bikes=1, docks=11),
        station_hour(EMPTY, T + 3 * HOUR, bikes=1, docks=11),
        station_hour(BROKEN, T + HOUR, bikes=5, docks=5),
        station_hour(BROKEN, T + 2 * HOUR, flow_marks=3, bikes=5, docks=5),
        station_hour(BROKEN, T + 3 * HOUR, bikes=5, docks=5),
        station_hour(DEAD, T, bikes=0, docks=10, is_dead=True),
        *(
            station_hour(DEAD, T + step * HOUR, bikes=0, docks=10, readings_empty=60, is_dead=True)
            for step in (1, 2, 3)
        ),
        station_hour(WRONG, T, bikes=5, docks=5),
        station_hour(WRONG, T + HOUR, bikes=3, docks=7),
        station_hour(WRONG, T + 2 * HOUR, bikes=0, docks=10),
        station_hour(WRONG, T + 3 * HOUR, bikes=2, docks=8),
        station_hour(LATE, T, bikes=5, docks=5),
        station_hour(LATE, T + HOUR, bikes=10, docks=0),
        station_hour(LATE, T + 2 * HOUR, bikes=8, docks=2),
        station_hour(LATE, T + 3 * HOUR, bikes=8, docks=2),
    ]
    # EMPTY's usual rate for the hour 09:00 to 10:00 Paris: 6 pick-ups in each of two
    # earlier working days, all 60 minutes served.
    hours += [
        station_hour(station_id, ts, pickups=6, bikes=6, docks=6)
        for ts in (utc(11, 30, 9), utc(12, 1, 9))
        for station_id in (EMPTY, DEAD)
    ]
    await _save_hours(session_factory, hours)
    hour_id = uuid.uuid4()
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": hour_id,
                "clock": T,
                "run_kind": tables.RunKind.REPLAY,
                "label": LABEL,
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": T,
                "finished_at": T,
            }
        ],
    )
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                FILLS,
                direction="remove_bikes",
                bikes_needed=4,
                deadline_ts=T,
                reason="Returns are running high this morning [q1].",
            ),
            _decision(
                hour_id,
                EMPTY,
                direction="add_bikes",
                bikes_needed=1,
                deadline_ts=T,
            ),
            _decision(
                hour_id,
                BROKEN,
                source=tables.DecisionSource.FAILED,
                direction=None,
                bikes_needed=0,
                deadline_ts=None,
            ),
            _decision(
                hour_id,
                DEAD,
                direction="add_bikes",
                bikes_needed=2,
                deadline_ts=T,
            ),
        ],
    )


def _rows(path: pathlib.Path) -> list[dict[str, str]]:
    """The rows of a CSV file the command wrote."""
    with path.open(newline="") as file:
        return list(csv.DictReader(file))


async def test_a_failed_run_is_no_move_even_where_its_row_holds_one(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """A failed run's row held the calculation's move until 17 December 2026."""
    await _build(session_factory)
    async with session_factory.begin() as session:
        await session.execute(
            sqlalchemy.update(tables.StationDecision)
            .where(tables.StationDecision.station_id == FILLS)
            .values(source=tables.DecisionSource.FAILED)
        )
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)

    (fills,) = [
        row
        for row in _rows(tmp_path / "whole_day.csv")
        if (int(row["station_id"]), row["fill"]) == (FILLS, "served_rate")
    ]
    assert (float(fills["no_move"]), float(fills["agent"])) == (4.0, 4.0)


async def test_the_whole_day_plays_the_agents_moves_with_hidden_riders_and_dead_stations(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Only the 3 hours after T have rows, so each station's day is those hours: the
    totals are the hand-played ones of the module docstring. BROKEN's run failed, so
    no move is made there; its hour 2 is left out, and its other hours have no riders."""
    await _build(session_factory)
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)

    days = {(int(row["station_id"]), row["fill"]): row for row in _rows(tmp_path / "whole_day.csv")}
    rungs = ("no_move", "agent")
    turned_away = lambda station, fill: {rung: float(days[station, fill][rung]) for rung in rungs}
    assert turned_away(FILLS, "served_rate") == {"no_move": 4.0, "agent": 0.0}
    # EMPTY's 3 hidden pick-ups are what the agent saves a rider from.
    assert turned_away(EMPTY, "served_rate") == {"no_move": 2.0, "agent": 1.0}
    # Two sides only: code moves no bikes any more.
    assert not {"code", "code_moves"} & days[FILLS, "served_rate"].keys()
    assert not {"averages", "averages_moves"} & days[FILLS, "served_rate"].keys()
    assert set(turned_away(EMPTY, "none").values()) == {0.0}
    # A dead station's riders aren't counted, at either step.
    for fill in ("served_rate", "hourly_served_rate"):
        assert days[DEAD, fill]["scored"] == "True"
        assert set(turned_away(DEAD, fill).values()) == {0.0}
    # Hourly netting gives the same answers here: every rider is in one quarter.
    assert turned_away(FILLS, "hourly_served_rate") == turned_away(FILLS, "served_rate")
    assert (
        days[BROKEN, "served_rate"]["agent_moves"],
        days[FILLS, "served_rate"]["agent_moves"],
    ) == (
        "0",
        "1",
    )

    summary = json.loads((tmp_path / "summary.json").read_text())
    served = summary["dev"]["fills"]["served_rate"]
    assert {rung: served[rung] for rung in rungs} == {"no_move": 6.0, "agent": 1.0}
    assert "code" not in served
    assert "averages" not in served
    # Six stations, each scored on the 3 hours it has: 21 hours of the day left out at
    # each, and BROKEN's hour 2 as well.
    assert (served["station_days"], served["unscored_hours"]) == (6, 6 * 21 + 1)
    report = (tmp_path / "report.md").read_text()
    assert report.startswith("# Move-decision eval: eval-test")
    assert "| served_rate | 6 | 127 | 6.0 | 5.0 |\n" in report


async def test_the_command_reads_database_url_and_writes_the_files(
    session_factory: SessionFactory,
    database_url: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _build(session_factory)
    monkeypatch.setenv("DATABASE_URL", database_url)
    await asyncio.to_thread(evals_command.main, ["--label", LABEL, "--out", str(tmp_path)])
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["dev"]["days"] == 1
    written = await asyncio.to_thread(lambda: {path.name for path in tmp_path.iterdir()})
    # The whole-day replay only: no decision gets a score of its own.
    assert written == {"whole_day.csv", "day_hours.csv", "summary.json", "report.md"}
    # Code's own need list is no longer replayed: its flag is gone.
    for gone in (["--code-days", "2026-12-02", "2026-12-02"], ["--label", LABEL, "--code-days"]):
        with pytest.raises(SystemExit):
            evals_command.main([*gone, "--out", str(tmp_path)])


DAY_STATION = 21


def _landing(clock: datetime.datetime, move: Move) -> int:
    """The hour of the day a move lands in: its clock's hour plus its deadline's offset."""
    return clock.hour + move.at_hour


def test_moves_are_applied_in_the_order_they_land_and_the_gap_runs_between_landings() -> None:
    """A, advised at 08:00 for 10:00, lands after B, advised at 09:00 for 09:00: B goes
    first and A lands 1 hour after it, so A is blocked. D lands 2 hours after B, still
    within the gap: blocked. C lands 3 hours after B: applied."""
    a = (utc(12, 2, 8), Move("remove_bikes", 3, 2))
    b = (utc(12, 2, 9), Move("remove_bikes", 3, 0))
    c = (utc(12, 2, 12), Move("remove_bikes", 1, 0))
    d = (utc(12, 2, 10), Move("add_bikes", 1, 1))
    assert _applied([a, b, c, d], _landing) == [b, c]


def test_of_two_moves_landing_in_one_hour_the_one_advised_later_is_applied() -> None:
    older = (utc(12, 2, 8), Move("add_bikes", 2, 1))
    newer = (utc(12, 2, 9), Move("remove_bikes", 1, 0))
    nothing = (utc(12, 2, 9), Move(None, 0, 0))
    assert _applied([newer, older], _landing) == [newer]
    # Only real moves compete: a later "no move" doesn't cancel the earlier advice.
    assert _applied([older, nothing], _landing) == [older]


async def test_the_whole_day_carries_the_count_and_skips_a_move_too_soon_after_another(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Paris day 2 Dec runs from 1 Dec 23:00 to 2 Dec 23:00 UTC. The station sits at 8 of 10
    all day, except the 3 hours after T, whose riders are (1, 4), (0, 3), (5, 0).

    The agent says remove 3 now at T and again at T+1h. Only the first is applied (the
    second comes 1 hour after an applied move). No move: 8 -> 11 (1) -> 13 (3) -> 5, 4
    turned away. Agent: 5 -> 8 -> 11 (1) -> 5, one; had its second move been applied, none.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    first = utc(12, 1, 23)
    riders = {T + HOUR: (1, 4), T + 2 * HOUR: (0, 3), T + 3 * HOUR: (5, 0)}
    await _save_hours(
        session_factory,
        [
            station_hour(
                DAY_STATION,
                first + step * HOUR,
                pickups=riders.get(first + step * HOUR, (0, 0))[0],
                returns=riders.get(first + step * HOUR, (0, 0))[1],
                bikes=8,
                docks=2,
            )
            for step in range(25)
        ],
    )
    rows: dict[type[Base], list[dict[str, object]]] = {
        tables.AgentHour: [],
        tables.StationDecision: [],
    }
    for clock in (T, T + HOUR):
        hour_id = uuid.uuid4()
        rows[tables.AgentHour].append(
            {
                "hour_id": hour_id,
                "clock": clock,
                "run_kind": tables.RunKind.REPLAY,
                "label": "day-test",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": clock,
                "finished_at": clock,
            }
        )
        rows[tables.StationDecision].append(
            _decision(
                hour_id,
                DAY_STATION,
                clock=clock,
                direction="remove_bikes",
                bikes_needed=3,
                deadline_ts=clock,
            )
        )
    for model, saved in rows.items():
        await save(session_factory, model, saved)

    await score_label(session_factory, label="day-test", out_dir=tmp_path, stations=[DAY_STATION])

    day = next(row for row in _rows(tmp_path / "whole_day.csv") if row["fill"] == "served_rate")
    assert day["scored"] == "True"
    assert {rung: float(day[rung]) for rung in ("no_move", "agent")} == {
        "no_move": 4.0,
        "agent": 1.0,
    }
    assert day["agent_moves"] == "1"


async def _save_day_decisions(
    session_factory: SessionFactory,
    label: str,
    station_id: int,
    moves: dict[datetime.datetime, int],
) -> None:
    """One agent hour per clock, each with the agent's move: remove that many bikes now."""
    rows: dict[type[Base], list[dict[str, object]]] = {
        tables.AgentHour: [],
        tables.StationDecision: [],
    }
    for clock, agent in moves.items():
        hour_id = uuid.uuid4()
        rows[tables.AgentHour].append(
            {
                "hour_id": hour_id,
                "clock": clock,
                "run_kind": tables.RunKind.REPLAY,
                "label": label,
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": clock,
                "finished_at": clock,
            }
        )
        rows[tables.StationDecision].append(
            _decision(
                hour_id,
                station_id,
                clock=clock,
                direction="remove_bikes",
                bikes_needed=agent,
                deadline_ts=clock,
            )
        )
    for model, saved in rows.items():
        await save(session_factory, model, saved)


async def test_the_whole_day_skips_an_unfit_hour_and_restarts_from_the_real_count(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The station sits at 8 of 10 all day. The hour before T has 3 returns; the hour after T
    has too few flow marks (and 5 returns, which must not count); the next has 4 returns.

    The agent says remove 3 at T and again at T+1h. The move at T falls in the unfit
    hour, so it isn't applied, and the 2-hour rule counts only applied moves: the one at
    T+1h is applied. The replay restarts at T+1h from the real count, 8. No move: 1
    (before T) + 2 (8 + 4 - 10) = 3. Agent: 1 + 0 (5 + 4). The running totals, from the
    same replay, never see hour T.
    The count at the day's start isn't saved, so the first hour has nothing to start
    from and is left out too: 2 hours left out.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    first = utc(12, 1, 23)
    special = {
        T: {"returns": 3},
        T + HOUR: {"returns": 5, "flow_marks": 3},
        T + 2 * HOUR: {"returns": 4},
    }
    await _save_hours(
        session_factory,
        [
            station_hour(
                DAY_STATION,
                first + step * HOUR,
                bikes=8,
                docks=2,
                **special.get(first + step * HOUR, {}),
            )
            for step in range(1, 25)
        ],
    )
    await _save_day_decisions(session_factory, "skip-test", DAY_STATION, {T: 3, T + HOUR: 3})

    await score_label(session_factory, label="skip-test", out_dir=tmp_path, stations=[DAY_STATION])

    day = next(row for row in _rows(tmp_path / "whole_day.csv") if row["fill"] == "served_rate")
    assert (day["scored"], day.get("unscored_hours")) == ("True", "2")
    assert {rung: float(day[rung]) for rung in ("no_move", "agent")} == {
        "no_move": 3.0,
        "agent": 1.0,
    }
    assert day["agent_moves"] == "1"
    hours = {
        datetime.datetime.fromisoformat(row["clock"]): row
        for row in _rows(tmp_path / "day_hours.csv")
        if row["fill"] == "served_rate"
    }
    assert len(hours) == 24
    # Rows are keyed by the hour's start: the unfit hour is the one starting at T.
    left_out = {
        clock: row["why_not_scored"] for clock, row in hours.items() if row["scored"] != "True"
    }
    assert left_out == {T: "missing_flows", first: "no_reading"}
    turned_away = {
        clock: (float(row["no_move"]), float(row["agent"]))
        for clock, row in hours.items()
        if row["scored"] == "True" and (float(row["no_move"]) or float(row["agent"]))
    }
    assert turned_away == {T - HOUR: (1.0, 1.0), T + HOUR: (2.0, 0.0)}


INSIDE = 31


async def test_the_15_minute_replay_sees_trouble_inside_an_hour_that_hourly_netting_hides(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """A station at 9 of 10 gets 3 returns in the first quarter of hour 1 and 3 pick-ups in
    the last. Netted by the hour, nothing happens: 9 -> 9. In quarters, 9 + 3 overflows by
    2 riders with no dock, then 10 - 3 = 7. The agent removes 2 now: 7 -> 10 -> 7, nobody
    turned away. The station has rows for the 3 hours after T only, so its day is those.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    hours = [
        station_hour(INSIDE, T, bikes=9, docks=1),
        station_hour(INSIDE, T + HOUR, pickups=3, returns=3, bikes=7, docks=3),
        station_hour(INSIDE, T + 2 * HOUR, bikes=7, docks=3),
        station_hour(INSIDE, T + 3 * HOUR, bikes=7, docks=3),
    ]
    await save(session_factory, StationHour, hours)
    status = [row for hour in hours for row in _quarters(hour)[0]]
    flows = [row for hour in hours for row in _quarters(hour)[1]]
    first_quarter = next(row for row in flows if row["ts"] == T + QUARTER)
    last_quarter = next(row for row in flows if row["ts"] == T + HOUR)
    first_quarter["returns"], last_quarter["returns"] = 3, 0
    await save(session_factory, StationStatus, status)
    await save(session_factory, Flow, flows)
    hour_id = uuid.uuid4()
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": hour_id,
                "clock": T,
                "run_kind": tables.RunKind.REPLAY,
                "label": "inside-test",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": T,
                "finished_at": T,
            }
        ],
    )
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                INSIDE,
                direction="remove_bikes",
                bikes_needed=2,
                deadline_ts=T,
            )
        ],
    )

    await score_label(session_factory, label="inside-test", out_dir=tmp_path, stations=[INSIDE])

    days = {row["fill"]: row for row in _rows(tmp_path / "whole_day.csv")}
    rungs = ("no_move", "agent")
    assert days["served_rate"]["step"] == "15min"
    assert {rung: float(days["served_rate"][rung]) for rung in rungs} == {
        "no_move": 2.0,
        "agent": 0.0,
    }
    assert {rung: float(days["hourly_served_rate"][rung]) for rung in rungs} == dict.fromkeys(
        rungs, 0.0
    )
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["main_fill"] == "served_rate"


LATER = 51


async def test_a_move_for_a_later_hour_is_made_at_that_hour_not_that_quarter(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """A station at 5 of 10. Second quarter of hour 1: 4 pick-ups (to 1). First quarter of
    hour 2: 8 returns (to 9). First quarter of hour 3: 4 returns (13: 3 with no dock).

    The agent says remove 4 at the start of hour 3 (+2h): 9 - 4 = 5, then 9, nobody turned
    away. Made at the third quarter instead, it would empty the station early and lose 2.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    hours = [
        station_hour(LATER, T, bikes=5, docks=5),
        station_hour(LATER, T + HOUR, pickups=4, bikes=1, docks=9),
        station_hour(LATER, T + 2 * HOUR, returns=8, bikes=9, docks=1),
        station_hour(LATER, T + 3 * HOUR, returns=4, bikes=10, docks=0),
    ]
    await save(session_factory, StationHour, hours)
    quarters = [_quarters(hour) for hour in hours]
    await save(session_factory, StationStatus, [row for status, _ in quarters for row in status])
    flows = {row["ts"]: row for _, rows in quarters for row in rows}
    for ts, key, riders in (
        (T + HOUR, "pickups", 4),
        (T + 2 * HOUR, "returns", 8),
        (T + 3 * HOUR, "returns", 4),
    ):
        flows[ts][key] = 0
        flows[ts - 3 * QUARTER if key == "returns" else ts - 2 * QUARTER][key] = riders
    await save(session_factory, Flow, list(flows.values()))
    hour_id = uuid.uuid4()
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": hour_id,
                "clock": T,
                "run_kind": tables.RunKind.REPLAY,
                "label": "later-test",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": T,
                "finished_at": T,
            }
        ],
    )
    later = {"direction": "remove_bikes", "bikes_needed": 4, "deadline_ts": T + 2 * HOUR}
    await save(session_factory, tables.StationDecision, [_decision(hour_id, LATER, **later)])

    await score_label(session_factory, label="later-test", out_dir=tmp_path, stations=[LATER])

    day = next(row for row in _rows(tmp_path / "whole_day.csv") if row["fill"] == "served_rate")
    assert {rung: float(day[rung]) for rung in ("no_move", "agent")} == {
        "no_move": 3.0,
        "agent": 0.0,
    }
    assert day["agent_moves"] == "1"


DAWN = 52


async def test_each_day_starts_from_the_count_at_midnight_paris(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The label's one clock is on 2 Dec, so its day starts at 00:00 Paris, 23:00 UTC on
    1 Dec. The station holds 2 of 10 then. In the day's first hour 5 riders want a bike:
    with no move, 3 find none. That hour is scored from the count at the day's start."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    start = utc(12, 1, 23)
    hours = [
        station_hour(DAWN, start, bikes=2, docks=8),
        station_hour(DAWN, start + HOUR, pickups=5, bikes=0, docks=10),
    ]
    await _save_hours(session_factory, hours)
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": uuid.uuid4(),
                "clock": T,
                "run_kind": tables.RunKind.REPLAY,
                "label": "dawn-test",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": T,
                "finished_at": T,
            }
        ],
    )

    await score_label(session_factory, label="dawn-test", out_dir=tmp_path, stations=[DAWN])

    first = next(
        row for row in _rows(tmp_path / "day_hours.csv") if row["clock"] == start.isoformat()
    )
    assert first["scored"] == "True", first["why_not_scored"]
    assert float(first["no_move"]) == 3.0


async def test_a_label_with_no_finished_hours_is_a_clear_error(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    with pytest.raises(ValueError, match="no finished replay hours for label nope"):
        await score_label(session_factory, label="nope", out_dir=tmp_path, stations=[LATER])


GAPPY = 61


async def test_an_hour_whole_in_hours_but_not_in_quarters_is_left_out_of_the_quarters_only(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """A station whose hourly rows are whole but whose last 15-minute status row is missing:
    the hourly replay plays that hour, the 15-minute one leaves it out, and the summary is
    still written. The hour ending at T has no count before it, so both leave it out."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    hours = [station_hour(GAPPY, T + step * HOUR, bikes=5, docks=5) for step in range(4)]
    await save(session_factory, StationHour, hours)
    quarters = [_quarters(hour) for hour in hours]
    status = [row for rows, _ in quarters for row in rows if row["ts"] != T + 3 * HOUR]
    await save(session_factory, StationStatus, status)
    await save(session_factory, Flow, [row for _, rows in quarters for row in rows])
    hour_id = uuid.uuid4()
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": hour_id,
                "clock": T,
                "run_kind": tables.RunKind.REPLAY,
                "label": "gappy-test",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": T,
                "finished_at": T,
            }
        ],
    )
    move = {"direction": "add_bikes", "bikes_needed": 1, "deadline_ts": T}
    await save(session_factory, tables.StationDecision, [_decision(hour_id, GAPPY, **move)])

    summary = await score_label(
        session_factory, label="gappy-test", out_dir=tmp_path, stations=[GAPPY]
    )

    hours = {row["clock"]: row for row in _rows(tmp_path / "day_hours.csv")}
    assert hours[(T + 2 * HOUR).isoformat()]["why_not_scored"] == "missing_status"
    assert hours[(T + HOUR).isoformat()]["scored"] == "True"
    fills = summary["dev"]["fills"]
    assert (
        fills["served_rate"]["unscored_hours"],
        fills["hourly_served_rate"]["unscored_hours"],
    ) == (
        22,
        21,
    )


async def test_an_hour_with_no_calendar_row_is_not_scored(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The calendar ends on 1 Dec, so the hours after T (2 Dec) have no Paris hour or day
    kind to read a usual rate for: those hours are left out, and say why."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 4)
    hours = [station_hour(GAPPY, T + step * HOUR, bikes=5, docks=5) for step in range(4)]
    await _save_hours(session_factory, hours)
    hour_id = uuid.uuid4()
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": hour_id,
                "clock": T,
                "run_kind": tables.RunKind.REPLAY,
                "label": "no-calendar",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": T,
                "finished_at": T,
            }
        ],
    )
    move = {"direction": "add_bikes", "bikes_needed": 1, "deadline_ts": T}
    await save(session_factory, tables.StationDecision, [_decision(hour_id, GAPPY, **move)])

    summary = await score_label(
        session_factory, label="no-calendar", out_dir=tmp_path, stations=[GAPPY]
    )

    hours = {row["clock"]: row for row in _rows(tmp_path / "day_hours.csv")}
    assert {hours[(T + step * HOUR).isoformat()]["why_not_scored"] for step in range(3)} == {
        "missing_calendar"
    }
    assert {fill["station_days"] for fill in summary["dev"]["fills"].values()} == {0}


async def test_a_move_of_0_bikes_with_no_deadline_is_no_move(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """WRONG's agent answered "remove 0, no deadline" (NULL): no move in the replay,
    never a move "now"."""
    await _build(session_factory)
    async with session_factory() as session:
        hour_id = (await session.scalars(sqlalchemy.select(tables.AgentHour.hour_id))).one()
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                WRONG,
                direction="remove_bikes",
                bikes_needed=0,
                deadline_ts=None,
            )
        ],
    )
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)
    wrong = next(
        row
        for row in _rows(tmp_path / "whole_day.csv")
        if int(row["station_id"]) == WRONG and row["fill"] == "served_rate"
    )
    assert wrong["agent_moves"] == "0"


async def test_the_built_examples_label_is_never_scored(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Its hours were run on a copy of the data with a planted fault, so the real riders
    don't match what the agent saw: scoring them would be wrong."""
    with pytest.raises(ValueError, match="never scored"):
        await score_label(
            session_factory, label="built-examples", out_dir=tmp_path, stations=STATIONS
        )


STUCK, UNPICKED, FULLNOW = 71, 72, 73


async def test_every_station_is_replayed_even_one_the_agent_never_moved(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Three stations at T, each with 10 docks.

    STUCK holds 5, and 15 pick-ups come in hour 1: the agent adds the 5 there's room
    for, and even then 5 find no bike. No move turns 10 away, the agent 5. UNPICKED
    holds 2 and has no decision; 4 pick-ups come in hour 1, so both sides turn 2 away.
    FULLNOW is full and stays full with no riders and no decision: nobody is turned away.

    All stations: no move 10 + 2 = 12, the agent 5 + 2 = 7.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    await _save_hours(
        session_factory,
        [
            station_hour(STUCK, T, bikes=5, docks=5),
            station_hour(STUCK, T + HOUR, pickups=15, bikes=0, docks=10),
            station_hour(UNPICKED, T, bikes=2, docks=8),
            station_hour(UNPICKED, T + HOUR, pickups=4, bikes=0, docks=10),
            *(
                station_hour(station, T + step * HOUR, bikes=0, docks=10)
                for station in (STUCK, UNPICKED)
                for step in (2, 3)
            ),
            *(station_hour(FULLNOW, T + step * HOUR, bikes=10, docks=0) for step in range(4)),
        ],
    )
    hour_id = uuid.uuid4()
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": hour_id,
                "clock": T,
                "run_kind": tables.RunKind.REPLAY,
                "label": "every-station",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": T,
                "finished_at": T,
            }
        ],
    )
    await save(
        session_factory,
        tables.StationDecision,
        [_decision(hour_id, STUCK, direction="add_bikes", bikes_needed=5, deadline_ts=T)],
    )

    await score_label(
        session_factory,
        label="every-station",
        out_dir=tmp_path,
        stations=[STUCK, UNPICKED, FULLNOW],
    )

    days = {
        int(row["station_id"]): row
        for row in _rows(tmp_path / "whole_day.csv")
        if row["fill"] == "served_rate"
    }
    assert {station: float(row["agent"]) for station, row in days.items()} == {
        STUCK: 5.0,
        UNPICKED: 2.0,
        FULLNOW: 0.0,
    }
    served = json.loads((tmp_path / "summary.json").read_text())["dev"]["fills"]["served_rate"]
    assert {rung: served[rung] for rung in ("no_move", "agent")} == {"no_move": 12.0, "agent": 7.0}


async def test_every_replay_runs_off_the_event_loop(
    session_factory: SessionFactory, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay is CPU work: none of it may run on the thread of the event loop."""
    loop_thread = threading.get_ident()
    threads: set[int] = set()
    real = score_days.play_slices

    def spy(*args: Any, **kwargs: Any) -> Any:
        threads.add(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(score_days, "play_slices", spy)
    await _build(session_factory)
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)
    assert threads
    assert loop_thread not in threads
