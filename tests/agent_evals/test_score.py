"""The scoring command end to end: saved agent hours in a real Postgres in, results files out.

The world, at clock T = 2 Dec 2026 08:00 UTC (a Wednesday, 09:00 in Paris):

- FILLS (8 of 10 docks): riders of the next 3 hours (pick-ups, returns) are (1, 4),
  (0, 3), (5, 0). Code: remove 3 now. The agent changed it to remove 4 now. A truck
  took 5 bikes away in hour 2. Played by hand: no move turns 4 away (no dock), code 1,
  the agent 0, and the best with hindsight is remove 4 now, 0.
- EMPTY (0 of 12): hour 1 has 1 pick-up and 2 returns counted, but the station was
  empty for 30 minutes, and its usual pick-ups at that hour are 6 an hour (12 seen over
  120 served minutes on the two days before), so 3 more riders wanted a bike. Riders:
  (4, 2), (1, 1), (0, 0). Code: add 1 now; the agent kept it. No move: 2 no bike; code
  1; hindsight add 2, 0. With no estimate of hidden riders, hour 1 is (1, 2) and nobody
  is turned away under any move.
- BROKEN (5 of 10): code add 2 at hour 1, the agent failed (fallback). Hour 2 has only
  3 of its 4 flow rows, so it is not scored.
- DEAD (0 of 10): dead all 3 hours and "empty" all 60 minutes of each, with the same
  usual rate as EMPTY. A dead station's riders aren't counted, so every rung turns
  away 0 (not 18 hidden pick-ups). Code: add 2 now; the agent kept it.
- WRONG (5 of 10): on code's list as "remove 1 now", but it empties at the end of
  hour 2: real trouble, flagged the wrong way, so not caught. No decision was saved.
- LATE (5 of 10): full at the end of hour 1, flagged "remove 2" for the start of hour 2:
  the right way but too late. No decision was saved.

Each hour also has its four 15-minute rows, with all of the hour's riders in its last
quarter, so the 15-minute replay (the main one) and the hourly one agree on this world.
"""

import asyncio
import csv
import datetime
import json
import pathlib
import uuid
from typing import cast

import pytest
import sqlalchemy

from tests.agent_rows import (
    HOUR,
    SessionFactory,
    save,
    save_calendar,
    station_hour,
    station_status,
    utc,
)
from velib.agent import tables
from velib.agent.evals import __main__ as evals_command
from velib.agent.evals.replay import Move
from velib.agent.evals.score import World, _applied, score_label, trouble
from velib.models import Base, Flow, Station, StationHour, StationStatus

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


def _need(hour_id: uuid.UUID, station_id: int, rank: int, **move: object) -> dict[str, object]:
    """A listed `agent.needs` row at clock T; `move` sets the proposal (and may change the clock)."""
    return {
        "hour_id": hour_id,
        "clock": T,
        "station_id": station_id,
        "status": tables.NeedStatus.LISTED,
        "rank": rank,
        "name": f"S{station_id}",
        "bikes_now": None,
        "docks": None,
        "by_when": None,
        "chance": 0.5,
        "riders_expected": 3.0,
        "steps": [],
        "state": {},
        "threshold": "0.01",
        "sizing_rule": "middle_flows",
    } | move


def _decision(hour_id: uuid.UUID, station_id: int, **made: object) -> dict[str, object]:
    """An `agent.decisions` row at clock T; `made` sets the source, the decision and the move."""
    return {
        "hour_id": hour_id,
        "clock": T,
        "station_id": station_id,
        "agent_run_id": None,
        "on_need_list": True,
        "anomaly_fired": False,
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
        tables.Need,
        [
            _need(hour_id, FILLS, 1, direction="remove_bikes", bikes_needed=3, deadline_ts=T),
            _need(hour_id, EMPTY, 2, direction="add_bikes", bikes_needed=1, deadline_ts=T),
            _need(hour_id, BROKEN, 3, direction="add_bikes", bikes_needed=2, deadline_ts=T + HOUR),
            _need(hour_id, DEAD, 4, direction="add_bikes", bikes_needed=2, deadline_ts=T),
            _need(hour_id, WRONG, 5, direction="remove_bikes", bikes_needed=1, deadline_ts=T),
            _need(hour_id, LATE, 5, direction="remove_bikes", bikes_needed=2, deadline_ts=T + HOUR),
        ],
    )
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                FILLS,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.CHANGE,
                direction="remove_bikes",
                bikes_needed=4,
                deadline_ts=T,
                reason="Returns are running high this morning [q1].",
            ),
            _decision(
                hour_id,
                EMPTY,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.KEEP,
                direction="add_bikes",
                bikes_needed=1,
                deadline_ts=T,
            ),
            _decision(
                hour_id,
                BROKEN,
                source=tables.DecisionSource.FALLBACK,
                decision=None,
                direction="add_bikes",
                bikes_needed=2,
                deadline_ts=T + HOUR,
            ),
            _decision(
                hour_id,
                DEAD,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.KEEP,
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


async def test_scores_each_saved_decision_against_no_move_code_and_hindsight(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await _build(session_factory)
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)

    scored = {
        (int(row["station_id"]), row["fill"], row["rung"]): row
        for row in _rows(tmp_path / "decisions.csv")
    }
    turned_away = {
        key: float(row["turned_away"]) for key, row in scored.items() if row["scored"] == "True"
    }
    assert {
        rung: turned_away[FILLS, "served_rate", rung]
        for rung in ("no_move", "code", "agent", "hindsight")
    } == {
        "no_move": 4.0,
        "code": 1.0,
        "agent": 0.0,
        "hindsight": 0.0,
    }
    assert {
        rung: turned_away[EMPTY, "served_rate", rung]
        for rung in ("no_move", "code", "agent", "hindsight")
    } == {
        "no_move": 2.0,
        "code": 1.0,
        "agent": 1.0,
        "hindsight": 0.0,
    }
    assert turned_away[EMPTY, "none", "no_move"] == 0.0
    # A dead station's hour has no riders in hourly play too: scored, nobody turned away.
    assert turned_away[DEAD, "hourly_served_rate", "no_move"] == 0.0
    assert scored[DEAD, "hourly_served_rate", "code"]["scored"] == "True"
    # Hourly netting gives the same answers here: every rider is in one quarter.
    assert {
        rung: turned_away[FILLS, "hourly_served_rate", rung]
        for rung in ("no_move", "code", "agent", "hindsight")
    } == {"no_move": 4.0, "code": 1.0, "agent": 0.0, "hindsight": 0.0}
    assert {
        turned_away[DEAD, "served_rate", rung] for rung in ("no_move", "code", "hindsight")
    } == {0.0}
    assert scored[FILLS, "served_rate", "hindsight"]["move"] == "remove_bikes 4 at +0h"
    assert scored[BROKEN, "served_rate", "agent"]["scored"] == "False"
    assert scored[BROKEN, "served_rate", "agent"]["why_not_scored"] == "missing_flows"
    fills = scored[FILLS, "served_rate", "agent"]
    assert (
        fills["decision"],
        fills["direction_flip"],
        fills["truck_helped"],
        fills["cites_tool"],
    ) == (
        "change",
        "False",
        "True",
        "True",
    )

    summary = json.loads((tmp_path / "summary.json").read_text())
    served = summary["dev"]["fills"]["served_rate"]
    # Over the three scored decisions (DEAD adds 0 everywhere): no move 6, code 2, agent 1,
    # hindsight 0.
    assert served["rungs"]["agent"]["turned_away"] == 1.0
    assert served["rungs"]["code"]["riders_saved"] == 4.0
    # Riders saved count from no move (6 turned away): the agent saves 6 - 1 = 5 of
    # hindsight's 6 on the same stations.
    assert served["rungs"]["agent"]["share_of_ceiling"] == 5.0 / 6.0
    assert served["agent_minus_code"]["all"]["mean"] == -1 / 3
    assert served["agent_minus_code"]["all"]["better"] == 1
    assert served["agent_minus_code"]["changes"]["decisions"] == 1
    assert summary["dev"]["not_scored"] == {"missing_flows": 1}
    # Deadlines: FILLS filled at the end of hour 1 and was flagged "remove" for T: in time.
    # EMPTY was empty already at T, so it is not counted as new trouble. WRONG emptied but
    # was flagged "remove": trouble, not caught, and its flag is false. LATE was flagged
    # for after it filled: trouble, not caught in time, but its flag saw trouble.
    deadline = summary["dev"]["deadline"]["code"]
    assert (deadline["troubles"], deadline["flagged_before"]) == (3, 1)
    assert (
        deadline["flags"],
        deadline["flags_saw_trouble"],
        deadline["flags_without_trouble"],
    ) == (6, 3, 3)
    # The order of the rungs holds under every estimate; a pair's sign can still flip:
    # EMPTY's code-versus-no-move is -1 with hidden riders and 0 without.
    order = summary["dev"]["order"]
    assert order["served_rate"]["total_order"] == "agent < code < no_move = averages"
    assert order["none"]["same_total_order"] is True
    assert order["none"]["pairs"]["agent_vs_code"] == {"same_sign": 3, "other_sign": 0}
    assert order["none"]["pairs"]["code_vs_no_move"] == {"same_sign": 2, "other_sign": 1}
    # Every rung on all six stations at the clock; a station a rung didn't pick gets no move.
    # BROKEN is not scored. WRONG and LATE had no riders. The averages rung has no usual
    # flows for 3 hours anywhere, so it lists nobody: the same as no move.
    every = served["all_stations"]
    assert (every["station_hours"], every["scored"], every["not_scored"]) == (
        6,
        5,
        {"missing_flows": 1},
    )
    assert {rung: row["turned_away"] for rung, row in every["rungs"].items()} == {
        "no_move": 6.0,
        "code": 2.0,
        "agent": 1.0,
        "averages": 6.0,
        "hindsight": 0.0,
    }
    # The headline: the share of hindsight's riders saved, on all stations at every clock.
    assert {rung: row["share_of_ceiling"] for rung, row in every["rungs"].items()} == {
        "no_move": 0.0,
        "code": 4 / 6,
        "agent": 5 / 6,
        "averages": 0.0,
        "hindsight": 1.0,
    }
    assert every["rungs"]["code"]["riders_saved"] == 4.0
    # Code against averages, station-hour by station-hour: FILLS -3, EMPTY -1, three 0s.
    step = every["code_minus_averages"]
    assert (step["mean"], step["better"], step["same"], step["days_better"]) == (-0.8, 2, 3, 1)
    assert every["real_vans"] == {"station_hours": 5, "with_a_van": 1}
    assert every["per_day"] == [
        {
            "paris_date": "2026-12-02",
            "no_move": 6.0,
            "code": 2.0,
            "agent": 1.0,
            "averages": 6.0,
            "hindsight": 0.0,
        }
    ]
    report = (tmp_path / "report.md").read_text()
    assert report.startswith("# Move-decision eval: eval-test")
    assert "hourly netting" in report
    # The whole approach comes first; the same stations only compare the agent with code.
    assert report.index("## The ladder: each approach") < report.index("## Agent against code")
    assert "day as it happened" not in report
    assert "1 of 5 scored station-hours had a real van move" in report


async def test_hindsight_plays_every_station_and_the_same_stations_compare_only_agent_and_code(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await _build(session_factory)
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)
    every = {
        (int(row["station_id"]), row["fill"]): row
        for row in _rows(tmp_path / "all_stations.csv")
        if row["scored"] == "True"
    }
    # Hindsight's own move at a station no rung picked: WRONG and LATE have no riders, so
    # no move is best; FILLS's best is remove 4 now.
    assert every[FILLS, "served_rate"]["hindsight_move"] == "remove_bikes 4 at +0h"
    assert every[WRONG, "served_rate"]["hindsight_move"] == "no move"
    assert float(every[FILLS, "hourly_served_rate"]["hindsight"]) == 0.0
    assert every[FILLS, "served_rate"]["real_van"] == "True"
    rungs = {row["rung"] for row in _rows(tmp_path / "decisions.csv")}
    assert rungs == {"no_move", "averages", "code", "agent", "hindsight"}
    served = json.loads((tmp_path / "summary.json").read_text())["dev"]["fills"]["served_rate"]
    assert set(served["rungs"]) == {"no_move", "code", "agent", "hindsight"}
    assert "steps" not in served
    by_hour = served["all_stations"]["code_minus_averages_by"]["paris_hour"]
    assert by_hour == {"9": {"decisions": 5, "mean": -0.8, "better": 2, "worse": 0, "same": 3}}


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
    assert summary["dev"]["decisions"] == 4
    written = await asyncio.to_thread(lambda: {path.name for path in tmp_path.iterdir()})
    assert written == {
        "decisions.csv",
        "averages.csv",
        "whole_day.csv",
        "day_hours.csv",
        "all_stations.csv",
        "summary.json",
        "report.md",
    }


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

    Code says remove 4 now at T and again at T+1h; the agent says remove 3 now at both.
    Only the first of each is applied (the second comes 1 hour after an applied move).
    No move: 8 -> 11 (1) -> 13 (3) -> 5, 4 turned away. Code: 4 -> 7 -> 10 -> 5, none.
    Agent: 5 -> 8 -> 11 (1) -> 5, one; had its second move been applied, none.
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
        tables.Need: [],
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
        rows[tables.Need].append(
            _need(
                hour_id,
                DAY_STATION,
                1,
                clock=clock,
                direction="remove_bikes",
                bikes_needed=4,
                deadline_ts=clock,
            )
        )
        rows[tables.StationDecision].append(
            _decision(
                hour_id,
                DAY_STATION,
                clock=clock,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.CHANGE,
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
    assert {rung: float(day[rung]) for rung in ("no_move", "code", "agent")} == {
        "no_move": 4.0,
        "code": 0.0,
        "agent": 1.0,
    }
    assert (day["code_moves"], day["agent_moves"]) == ("1", "1")


async def _save_day_decisions(
    session_factory: SessionFactory,
    label: str,
    station_id: int,
    moves: dict[datetime.datetime, tuple[int, int]],
) -> None:
    """One agent hour per clock, each with code's remove (first number) and the agent's (second)."""
    rows: dict[type[Base], list[dict[str, object]]] = {
        tables.AgentHour: [],
        tables.Need: [],
        tables.StationDecision: [],
    }
    for clock, (code, agent) in moves.items():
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
        rows[tables.Need].append(
            _need(
                hour_id,
                station_id,
                1,
                clock=clock,
                direction="remove_bikes",
                bikes_needed=code,
                deadline_ts=clock,
            )
        )
        rows[tables.StationDecision].append(
            _decision(
                hour_id,
                station_id,
                clock=clock,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.CHANGE,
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

    Code says remove 4 at T and again at T+1h; the agent says remove 3 at both. The moves
    at T fall in the unfit hour, so neither is applied, and the 2-hour rule counts only
    applied moves: the ones at T+1h are applied. The replay restarts at T+1h from the
    real count, 8. No move: 1 (before T) + 2 (8 + 4 - 10) = 3. Code: 1 + 0 (4 + 4).
    Agent: 1 + 0 (5 + 4). The running totals, from the same replay, never see hour T.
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
    await _save_day_decisions(
        session_factory, "skip-test", DAY_STATION, {T: (4, 3), T + HOUR: (4, 3)}
    )

    await score_label(session_factory, label="skip-test", out_dir=tmp_path, stations=[DAY_STATION])

    day = next(row for row in _rows(tmp_path / "whole_day.csv") if row["fill"] == "served_rate")
    assert (day["scored"], day.get("unscored_hours")) == ("True", "2")
    assert {rung: float(day[rung]) for rung in ("no_move", "code", "agent")} == {
        "no_move": 3.0,
        "code": 1.0,
        "agent": 1.0,
    }
    assert (day["code_moves"], day["agent_moves"]) == ("1", "1")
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


EVENT_STATION = 22


async def test_a_trouble_is_counted_once_and_its_warning_runs_from_the_earliest_flag(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The station holds 5, 6, 7, 8, then 10 of 10 (full) at the end of the hour after
    T+1h, stays full one more hour, then drops to 9.

    All three clocks, T-1h, T and T+1h, see that fill coming: it is one trouble, at T+2h;
    staying full at T+3h is no new one. Code asks to remove 1 at T with a deadline of
    T+1h: flagged, warned 2 hours ahead. The agent asks to remove 1 at T-1h (3 hours
    ahead, the edge of the window), to add 2 at T (no empty came: a flag without
    trouble) and to remove 2 at T+1h: flagged, and the warning runs from the earliest
    flag, 3 hours. Its remove at T-2h, 4 hours ahead, is outside the 3 hours before the
    trouble: no warning from it, and nothing came in its own 3 hours. Under the old
    count, each clock saw it: 3 troubles.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    counts = {
        T - 2 * HOUR: 5,
        T - HOUR: 6,
        T: 7,
        T + HOUR: 8,
        T + 2 * HOUR: 10,
        T + 3 * HOUR: 10,
        T + 4 * HOUR: 9,
    }
    await _save_hours(
        session_factory,
        [
            station_hour(EVENT_STATION, end, bikes=bikes, docks=10 - bikes)
            for end, bikes in counts.items()
        ],
    )
    hours, needs, decisions = [], [], []
    for clock, code, agent in (
        (T - 2 * HOUR, None, ("remove_bikes", 1, T - 2 * HOUR)),
        (T - HOUR, None, ("remove_bikes", 1, T - HOUR)),
        (T, ("remove_bikes", 1, T + HOUR), ("add_bikes", 2, T)),
        (T + HOUR, None, ("remove_bikes", 2, T + HOUR)),
    ):
        hour_id = uuid.uuid4()
        hours.append(
            {
                "hour_id": hour_id,
                "clock": clock,
                "run_kind": tables.RunKind.REPLAY,
                "label": "event-test",
                "status": tables.HourStatus.OK,
                "why": None,
                "forecast_run_id": None,
                "started_at": clock,
                "finished_at": clock,
            }
        )
        if code is not None:
            needs.append(
                _need(
                    hour_id,
                    EVENT_STATION,
                    1,
                    clock=clock,
                    direction=code[0],
                    bikes_needed=code[1],
                    deadline_ts=code[2],
                )
            )
        decisions.append(
            _decision(
                hour_id,
                EVENT_STATION,
                clock=clock,
                on_need_list=code is not None,
                anomaly_fired=code is None,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.CHANGE,
                direction=agent[0],
                bikes_needed=agent[1],
                deadline_ts=agent[2],
            )
        )
    await save(session_factory, tables.AgentHour, hours)
    await save(session_factory, tables.Need, needs)
    await save(session_factory, tables.StationDecision, decisions)

    summary = await score_label(
        session_factory, label="event-test", out_dir=tmp_path, stations=[EVENT_STATION]
    )

    deadline = summary["dev"]["deadline"]
    assert deadline["agent"] == {
        "troubles": 1,
        "flagged_before": 1,
        "median_warning_hours": 3.0,
        "flags": 4,
        "flags_saw_trouble": 2,
        "flags_truck": 0,
        "flags_without_trouble": 2,
    }
    assert deadline["code"] == {
        "troubles": 1,
        "flagged_before": 1,
        "median_warning_hours": 2.0,
        "flags": 1,
        "flags_saw_trouble": 1,
        "flags_truck": 0,
        "flags_without_trouble": 0,
    }


INSIDE = 31


async def test_the_15_minute_replay_sees_trouble_inside_an_hour_that_hourly_netting_hides(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """A station at 9 of 10 gets 3 returns in the first quarter of hour 1 and 3 pick-ups in
    the last. Netted by the hour, nothing happens: 9 -> 9. In quarters, 9 + 3 overflows by
    2 riders with no dock, then 10 - 3 = 7. Code says remove 2 now: 7 -> 10 -> 7, nobody
    turned away. The best move with hindsight is the same.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    # Usual riders on two earlier working days: 1 return an hour around the clock, so
    # the averages rung (code's steps on usual flows) sees 10, 11, 12 of 10: full at step 1.
    history = [
        station_hour(INSIDE, utc(month, day, hour), returns=1, bikes=5, docks=5)
        for month, day in ((11, 30), (12, 1))
        for hour in range(7, 13)
    ]
    hours = [
        *history,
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
        tables.Need,
        [_need(hour_id, INSIDE, 1, direction="remove_bikes", bikes_needed=2, deadline_ts=T)],
    )
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                INSIDE,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.KEEP,
                direction="remove_bikes",
                bikes_needed=2,
                deadline_ts=T,
            )
        ],
    )

    await score_label(session_factory, label="inside-test", out_dir=tmp_path, stations=[INSIDE])

    scored = {(row["fill"], row["rung"]): row for row in _rows(tmp_path / "decisions.csv")}
    turned_away = {key: float(row["turned_away"]) for key, row in scored.items()}
    assert {rung: turned_away["served_rate", rung] for rung in ("no_move", "code")} == {
        "no_move": 2.0,
        "code": 0.0,
    }
    assert scored["served_rate", "hindsight"]["move"] == "remove_bikes 2 at +0h"
    assert scored["served_rate", "code"]["step"] == "15min"
    # Rung 1 sizes as code does: remove 2 now leaves 7 + 3 = 10, nobody turned away.
    assert scored["served_rate", "averages"]["move"] == "remove_bikes 2 at +0h"
    assert turned_away["served_rate", "averages"] == 0.0
    assert {rung: turned_away["hourly_served_rate", rung] for rung in ("no_move", "code")} == {
        "no_move": 0.0,
        "code": 0.0,
    }
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["main_fill"] == "served_rate"


LATER = 51


async def test_a_move_for_a_later_hour_is_made_at_that_hour_not_that_quarter(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """A station at 5 of 10. Second quarter of hour 1: 4 pick-ups (to 1). First quarter of
    hour 2: 8 returns (to 9). First quarter of hour 3: 4 returns (13: 3 with no dock).

    Code says remove 4 at the start of hour 3 (+2h): 9 - 4 = 5, then 9, nobody turned
    away. Made at the third quarter instead, it would empty the station early and lose 2.
    The best move with hindsight is remove 3 at +2h (2 bikes still leaves 1 with no dock).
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
    await save(session_factory, tables.Need, [_need(hour_id, LATER, 1, **later)])
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                LATER,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.KEEP,
                **later,
            )
        ],
    )

    await score_label(session_factory, label="later-test", out_dir=tmp_path, stations=[LATER])

    scored = {(row["fill"], row["rung"]): row for row in _rows(tmp_path / "decisions.csv")}
    assert {
        rung: float(scored["served_rate", rung]["turned_away"])
        for rung in ("no_move", "code", "hindsight")
    } == {"no_move": 3.0, "code": 0.0, "hindsight": 0.0}
    assert scored["served_rate", "code"]["move"] == "remove_bikes 4 at +2h"
    assert scored["served_rate", "hindsight"]["move"] == "remove_bikes 3 at +2h"


async def test_a_label_with_no_finished_hours_is_a_clear_error(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    with pytest.raises(ValueError, match="no finished replay hours for label nope"):
        await score_label(session_factory, label="nope", out_dir=tmp_path, stations=[LATER])


GAPPY = 61


async def test_a_decision_scored_in_hours_but_not_in_quarters_is_left_out_of_the_quarters_only(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """A station whose hourly rows are whole but whose last 15-minute status row is missing:
    the hourly replay scores it, the 15-minute one can't, and the summary is still written."""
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
    await save(session_factory, tables.Need, [_need(hour_id, GAPPY, 1, **move)])
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                GAPPY,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.KEEP,
                **move,
            )
        ],
    )

    summary = await score_label(
        session_factory, label="gappy-test", out_dir=tmp_path, stations=[GAPPY]
    )

    scored = {(row["fill"], row["rung"]): row for row in _rows(tmp_path / "decisions.csv")}
    assert scored["served_rate", "code"]["why_not_scored"] == "missing_status"
    assert scored["hourly_served_rate", "code"]["scored"] == "True"
    assert summary["dev"]["not_scored"] == {"missing_status": 1}
    assert summary["dev"]["order"]["hourly_served_rate"]["pairs"]["agent_vs_code"] == {
        "same_sign": 0,
        "other_sign": 0,
    }


async def test_an_hour_with_no_calendar_row_is_not_scored(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The calendar ends on 1 Dec, so the hours after T (2 Dec) have no Paris hour or day
    kind to read a usual rate for: the decision is not scored, and says why."""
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
    await save(session_factory, tables.Need, [_need(hour_id, GAPPY, 1, **move)])
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                GAPPY,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.KEEP,
                **move,
            )
        ],
    )

    summary = await score_label(
        session_factory, label="no-calendar", out_dir=tmp_path, stations=[GAPPY]
    )

    scored = {(row["fill"], row["rung"]): row for row in _rows(tmp_path / "decisions.csv")}
    assert scored["served_rate", "code"]["why_not_scored"] == "missing_calendar"
    assert scored["hourly_served_rate", "code"]["scored"] == "False"
    assert summary["dev"]["not_scored"] == {"missing_calendar": 1}


async def test_a_need_of_0_bikes_with_no_deadline_is_no_move_and_no_flag(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Since the job saves a 0-bike need with no deadline (NULL), WRONG's listed need
    becomes "remove 0, no deadline": no move in the replay and no flag in the deadlines,
    never a move "now". The agent kept it as saved: remove 0, no deadline."""
    await _build(session_factory)
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.update(tables.Need)
            .where(tables.Need.station_id == WRONG)
            .values(bikes_needed=0, deadline_ts=None, by_when=None)
        )
        hour_id = (await session.scalars(sqlalchemy.select(tables.AgentHour.hour_id))).one()
    await save(
        session_factory,
        tables.StationDecision,
        [
            _decision(
                hour_id,
                WRONG,
                source=tables.DecisionSource.AGENT,
                decision=tables.Decision.KEEP,
                direction="remove_bikes",
                bikes_needed=0,
                deadline_ts=None,
            )
        ],
    )
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)
    wrong = {
        row["rung"]: row
        for row in _rows(tmp_path / "decisions.csv")
        if int(row["station_id"]) == WRONG and row["fill"] == "served_rate"
    }
    assert wrong["code"]["code_move"] == "no move"
    deadline = json.loads((tmp_path / "summary.json").read_text())["dev"]["deadline"]
    # Six flags before, WRONG's false one among them; now five, two of them false.
    assert (deadline["code"]["flags"], deadline["code"]["flags_without_trouble"]) == (5, 2)
    assert deadline["agent"]["flags"] == 4


async def test_an_agent_change_to_no_move_is_no_flag_even_where_code_flagged(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The agent changed FILLS from code's "remove 3 now" to no move: the agent's flags lose
    FILLS (4 decided stations, 3 flags left); code keeps its 6 and its catch at FILLS."""
    await _build(session_factory)
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.update(tables.StationDecision)
            .where(tables.StationDecision.station_id == FILLS)
            .values(direction=None, bikes_needed=0, deadline_ts=None)
        )
    await score_label(session_factory, label=LABEL, out_dir=tmp_path, stations=STATIONS)
    deadline = json.loads((tmp_path / "summary.json").read_text())["dev"]["deadline"]
    assert (deadline["agent"]["flags"], deadline["agent"]["flagged_before"]) == (3, 0)
    assert (deadline["code"]["flags"], deadline["code"]["flagged_before"]) == (6, 1)


async def test_the_built_examples_label_is_never_scored(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Its hours were run on a copy of the data with a planted fault, so the real riders
    don't match what the agent saw: scoring them would be wrong."""
    with pytest.raises(ValueError, match="never scored"):
        await score_label(
            session_factory, label="built-examples", out_dir=tmp_path, stations=STATIONS
        )


def _world(hours: dict[datetime.datetime, int], quarters: dict[datetime.datetime, dict]) -> World:
    """A world for station 1 of 10 docks: real bikes at each hour end, and 15-minute readings."""
    return World(
        hours={
            (1, end): StationHour(**station_hour(1, end, bikes=bikes, docks=10 - bikes))
            for end, bikes in hours.items()
        },
        flows={},
        status={
            (1, mark): StationStatus(**station_status(1, mark, **found))
            for mark, found in quarters.items()
        },
        calendar={},
        usuals={},
    )


def test_trouble_is_dated_by_the_first_quarter_really_empty_or_full() -> None:
    # Full at the end of hour 2; its minute readings first show full in the quarter ending
    # T+1h30, so the trouble is dated at that quarter's start, T+1h15.
    world = _world(
        {T + HOUR: 8, T + 2 * HOUR: 10, T + 3 * HOUR: 0},
        {
            T + HOUR + QUARTER: {"readings_empty": 2},  # empty minutes date no full
            T + HOUR + 2 * QUARTER: {"readings_full": 3},
            T + 2 * HOUR: {"readings_full": 15},
        },
    )
    assert trouble(1, T, world) == ("full", T + HOUR + QUARTER)


def test_trouble_takes_the_earliest_hour_end_and_falls_back_to_it() -> None:
    # Empty at the end of hour 2 and full at hour 3: the earliest wins. Its minutes are not
    # at hand, so it is dated at the end of hour 2.
    world = _world({T + HOUR: 3, T + 2 * HOUR: 0, T + 3 * HOUR: 10}, {})
    assert trouble(1, T, world) == ("empty", T + 2 * HOUR)
    # The quarter that shows it can be no later than that hour's end: full minutes in the
    # quarters after it date nothing.
    later = _world({T + 3 * HOUR: 10}, {T + 3 * HOUR + 2 * QUARTER: {"readings_full": 15}})
    assert trouble(1, T, later) == ("full", T + 3 * HOUR)
    # The station's minutes before the clock are not in the window.
    before = _world({T + HOUR: 0}, {T: {"readings_empty": 15}, T + QUARTER: {"readings_empty": 2}})
    assert trouble(1, T, before) == ("empty", T)


def test_a_station_already_empty_at_the_clock_is_no_trouble_unless_an_hour_end_is() -> None:
    # Empty at the clock (its minutes too), then 3 bikes at each of the 3 hour ends.
    world = _world(
        {T: 0, T + HOUR: 3, T + 2 * HOUR: 3, T + 3 * HOUR: 3},
        {T: {"readings_empty": 15}, T + QUARTER: {"readings_empty": 15}},
    )
    assert trouble(1, T, world) is None


def test_no_trouble_when_the_count_never_reaches_a_side() -> None:
    world = _world(
        {T + HOUR: 1, T + 2 * HOUR: 9, T + 4 * HOUR: 0},  # empty only after the 3 hours
        {T + QUARTER: {"readings_empty": 4}},  # minutes empty, but no hour end
    )
    assert trouble(1, T, world) is None
