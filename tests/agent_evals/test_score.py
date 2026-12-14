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
"""

import asyncio
import csv
import datetime
import json
import pathlib
import uuid

import pytest

from tests.agent_rows import HOUR, SessionFactory, save, save_calendar, station_hour, utc
from velib.agent import tables
from velib.agent.evals import __main__ as evals_command
from velib.agent.evals.score import score_label
from velib.models import Base, Station, StationHour

T = utc(12, 2, 8)
FILLS, EMPTY, BROKEN, DEAD, WRONG, LATE = 11, 12, 13, 14, 15, 16
STATIONS = (FILLS, EMPTY, BROKEN, DEAD, WRONG, LATE)
LABEL = "eval-test"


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
    await save(session_factory, StationHour, hours)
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
    assert (deadline["trouble"], deadline["caught_in_time"]) == (3, 1)
    assert (deadline["flags"], deadline["flags_saw_trouble"], deadline["flags_false"]) == (6, 3, 3)
    # The order of the rungs holds under every estimate; a pair's sign can still flip:
    # EMPTY's code-versus-no-move is -1 with hidden riders and 0 without.
    order = summary["dev"]["order"]
    assert order["served_rate"]["total_order"] == "agent < code < no_move"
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
    }
    assert every["rungs"]["code"]["riders_saved"] == 4.0
    assert every["versus_code"]["averages"]["mean"] == 0.8
    assert every["per_day"] == [
        {"paris_date": "2026-12-02", "no_move": 6.0, "code": 2.0, "agent": 1.0, "averages": 6.0}
    ]
    report = (tmp_path / "report.md").read_text()
    assert report.startswith("# Move-decision eval: eval-test")
    assert "hourly netting" in report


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
        "all_stations.csv",
        "summary.json",
        "report.md",
    }


DAY_STATION = 21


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
    await save(
        session_factory,
        StationHour,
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
