"""Code's own need list on whole development days, from saved Timestral forecasts, no agent.

The world: Paris day 2 Dec 2026, with one Timestral run, at T = 08:00 UTC. Station FULL
holds 8 of 10, and its forecast (every one of the 21 levels the same) has riders
(pick-ups, returns) of (1, 4), (0, 3), (5, 0): 11, 14, 9 bikes, full at step 1. Code's
own steps list it: remove 4 now. The real riders are the same, so no move turns away 4,
code 0. Station CALM holds 5 of 10 with no riders and isn't listed. No other clock of
the day has a forecast run.
"""

import asyncio
import datetime
import decimal
import json
import pathlib
import threading
import uuid
from collections.abc import Mapping
from typing import Any, cast

import pytest

from tests.evals.moves.test_score import _rows, _save_hours
from tests.support.agent_rows import (
    HOUR,
    SessionFactory,
    forecast_run,
    save,
    save_calendar,
    station_hour,
    utc,
)
from velib.agent import tables
from velib.agent.job.choosing import needs
from velib.agent.job.gathering import inputs
from velib.agent.job.setup.settings import job_settings
from velib.evals import __main__ as evals_command
from velib.evals.moves import score
from velib.evals.moves.replay import Move
from velib.evals.moves.score import score_code_days

T = utc(12, 2, 8)
FULL, CALM = 41, 42
DAY = datetime.date(2026, 12, 2)

type CodeMoves = list[dict[tuple[str, int], str]]


def _describe(move: Move) -> str:
    """A move as one short phrase, such as `remove_bikes 4 at +0h`."""
    if move.direction is None:
        return "no move"
    return f"{move.direction} {move.bikes} at +{move.at_hour}h"


@pytest.fixture
def code_moves(monkeypatch: pytest.MonkeyPatch) -> CodeMoves:
    """Code's list as each `score_code_days` call hands it to the whole-day replay.

    One dict per call: (clock, station) to code's move. No results file holds the list
    itself (no decision gets a score of its own), so the test reads it on its way in.
    """
    found: CodeMoves = []
    real = score._score

    async def spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
        needs_given = cast("Mapping[tuple[datetime.datetime, int], Move]", args[3])
        found.append(
            {
                (clock.isoformat(), station): _describe(move)
                for (clock, station), move in needs_given.items()
            }
        )
        return await real(*args, **kwargs)

    monkeypatch.setattr(score, "_score", spy)
    return found


def _flat_forecast(
    run: dict[str, Any], station_id: int, values: Mapping[tables.Target, list[float]]
) -> list[dict[str, object]]:
    """Forecast rows of one station: every level of each target's 3 steps is the same value."""
    return [
        {
            "forecast_run_id": run["forecast_run_id"],
            "source": run["source"],
            "as_of": run["as_of"],
            "run_kind": run["run_kind"],
            "station_id": station_id,
            "target": target,
            "target_ts": run["as_of"] + step * HOUR,
            "hours_ahead": step,
            "level": level,
            "value": value,
        }
        for target, steps in values.items()
        for step, value in enumerate(steps, start=1)
        for level in tables.KNOTS
    ]


async def _build(session_factory: SessionFactory) -> None:
    """Save the world of the module docstring."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    riders = {T + HOUR: (1, 4), T + 2 * HOUR: (0, 3), T + 3 * HOUR: (5, 0)}
    await _save_hours(
        session_factory,
        [
            station_hour(FULL, T, bikes=8, docks=2),
            *(
                station_hour(FULL, end, pickups=p, returns=r, bikes=8, docks=2)
                for end, (p, r) in riders.items()
            ),
            *(station_hour(CALM, T + step * HOUR, bikes=5, docks=5) for step in range(4)),
        ],
    )
    run = forecast_run(
        uuid.uuid4(), T, source=tables.Source.TIMESTRAL, run_kind=tables.RunKind.REPLAY
    )
    await save(session_factory, tables.ForecastRun, [run])
    await save(
        session_factory,
        tables.Forecast,
        _flat_forecast(
            run,
            FULL,
            {
                tables.Target.BIKES_AVAILABLE: [11.0, 14.0, 9.0],
                tables.Target.PICKUPS: [1.0, 0.0, 5.0],
                tables.Target.RETURNS: [4.0, 3.0, 0.0],
            },
        )
        + _flat_forecast(
            run,
            CALM,
            {
                tables.Target.BIKES_AVAILABLE: [5.0] * 3,
                tables.Target.PICKUPS: [0.0] * 3,
                tables.Target.RETURNS: [0.0] * 3,
            },
        ),
    )


async def test_code_from_saved_forecasts_is_replayed_over_the_whole_day(
    session_factory: SessionFactory, tmp_path: pathlib.Path, code_moves: CodeMoves
) -> None:
    await _build(session_factory)
    await score_code_days(
        session_factory, first_day=DAY, last_day=DAY, out_dir=tmp_path, stations=[FULL, CALM]
    )

    assert code_moves == [{(T.isoformat(), FULL): "remove_bikes 4 at +0h"}]
    days = {(int(row["station_id"]), row["fill"]): row for row in _rows(tmp_path / "whole_day.csv")}
    rungs = ("no_move", "code", "agent")
    # The agent rung plays code's own moves: there is no agent here.
    assert {rung: float(days[FULL, "served_rate"][rung]) for rung in rungs} == {
        "no_move": 4.0,
        "code": 0.0,
        "agent": 0.0,
    }
    assert {float(days[CALM, "served_rate"][rung]) for rung in rungs} == {0.0}
    assert not {"averages", "averages_moves"} & days[FULL, "served_rate"].keys()
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["label"] == "code 2026-12-02 to 2026-12-02"
    assert "observed" not in summary
    # Of the day's 24 clocks, the last 2 (21:00 and 22:00 UTC) run past Paris midnight and
    # are left out; 21 of the other 22 have no forecast run.
    assert (summary["clocks_without_forecast"], summary["clocks_past_the_last_day"]) == (21, 2)
    served = summary["dev"]["fills"]["served_rate"]
    assert {rung: served[rung] for rung in ("no_move", "code", "agent")} == {
        "no_move": 4.0,
        "code": 0.0,
        "agent": 0.0,
    }
    assert "averages" not in served
    report = (tmp_path / "report.md").read_text()
    assert (
        "| served_rate | 2 | 42 | 4.0 | 4.0 | 4.0 |" in report
    )  # 21 hours of each day have no rows
    assert "Averages" not in report


async def test_code_days_refuse_the_held_out_week(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    with pytest.raises(ValueError, match="held out"):
        await score_code_days(
            session_factory,
            first_day=DAY,
            last_day=datetime.date(2026, 12, 12),
            out_dir=tmp_path,
            stations=[FULL],
        )


LATER, EDGE = 43, 44
CROWD = (45, 46, 47, 48, 49, 50)


async def _build_two_clocks(session_factory: SessionFactory) -> None:
    """LATER and EDGE at T, the six CROWD stations at T + 1h (see the next test)."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    await _save_hours(
        session_factory,
        [
            station_hour(LATER, T, bikes=5, docks=5),
            station_hour(EDGE, T, bikes=5, docks=5),
            *(station_hour(station, T + HOUR, bikes=8, docks=2) for station in CROWD),
        ],
    )
    first = forecast_run(
        uuid.uuid4(), T, source=tables.Source.TIMESTRAL, run_kind=tables.RunKind.REPLAY
    )
    second = forecast_run(
        uuid.uuid4(), T + HOUR, source=tables.Source.TIMESTRAL, run_kind=tables.RunKind.REPLAY
    )
    await save(session_factory, tables.ForecastRun, [first, second])
    edge = _flat_forecast(
        first,
        EDGE,
        {
            tables.Target.BIKES_AVAILABLE: [5.0] * 3,
            tables.Target.PICKUPS: [0.0] * 3,
            tables.Target.RETURNS: [3.0] * 3,
        },
    )
    for row in edge:
        if (row["target"], row["hours_ahead"], row["level"]) == (
            tables.Target.BIKES_AVAILABLE,
            1,
            tables.KNOTS[-1],
        ):
            row["value"] = 10.0
    crowd = {
        tables.Target.BIKES_AVAILABLE: [11.0] * 3,
        tables.Target.PICKUPS: [0.0] * 3,
        tables.Target.RETURNS: [3.0] * 3,
    }
    await save(
        session_factory,
        tables.Forecast,
        _flat_forecast(
            first,
            LATER,
            {
                tables.Target.BIKES_AVAILABLE: [8.0, 12.0, 12.0],
                tables.Target.PICKUPS: [0.0] * 3,
                tables.Target.RETURNS: [3.0, 4.0, 0.0],
            },
        )
        + edge
        + [row for station in CROWD for row in _flat_forecast(second, station, crowd)],
    )


async def test_code_days_list_what_the_job_lists_at_every_clock(
    session_factory: SessionFactory, tmp_path: pathlib.Path, code_moves: CodeMoves
) -> None:
    """Parity: the eval's decided list is exactly the job's own `needs.work_out` and
    `needs.need_list` on the saved runs, station for station and move for move."""
    await _build_two_clocks(session_factory)
    stations = [LATER, EDGE, *CROWD]
    await score_code_days(
        session_factory, first_day=DAY, last_day=DAY, out_dir=tmp_path, stations=stations
    )
    decided = [(clock, station, move) for (clock, station), move in code_moves[0].items()]
    chosen = job_settings().need_list
    expected = []
    async with session_factory() as session:
        for clock in (T, T + HOUR):
            run = await inputs.forecast_run(session, clock, live_only=False)
            assert run is not None
            levels = await inputs.forecast_levels(session, run.forecast_run_id, stations)
            rows = await inputs.hourly_rows(session, stations, [clock])
            worked = [
                needs.work_out(
                    inputs.station_now(station, rows.get((station, clock)), levels),
                    threshold=chosen.threshold,
                )
                for station in stations
            ]
            for need in needs.need_list(worked, order=chosen.order):
                move = need.direction, need.bikes_needed, max((need.by_when_step or 1) - 1, 0)
                expected.append((clock.isoformat(), need.station_id, "{} {} at +{}h".format(*move)))
    assert sorted(decided) == sorted(expected)
    assert len(expected) == 8  # LATER and EDGE at T, the six CROWD stations at T + 1h


async def test_code_days_use_the_jobs_threshold_list_and_deadlines(
    session_factory: SessionFactory, tmp_path: pathlib.Path, code_moves: CodeMoves
) -> None:
    """The job's settings (threshold 0.01), its list and its deadline rule, end to end.

    At T: LATER (5 of 10, usual returns 3 then 4) is forecast at 8 then 12: full at step 2,
    so the deadline is the start of hour 2 (+1h), and removing 2 then keeps it at 10.
    EDGE (5 of 10, 3 returns an hour expected) is full only at the 0.99 level of step 1:
    a candidate at the job's threshold 0.01 (full at level 1 - 0.01), not at 0.50. Its
    9 returns over the 3 hours overflow by 4, so code removes 4 now. At T + 1h: six
    stations of the crowd, all alike and full at step 1: the job lists all six.
    """
    await _build_two_clocks(session_factory)
    await score_code_days(
        session_factory,
        first_day=DAY,
        last_day=DAY,
        out_dir=tmp_path,
        stations=[LATER, EDGE, *CROWD],
    )
    code = code_moves[0]
    at_t = {station: move for (clock, station), move in code.items() if clock == T.isoformat()}
    later = {station for clock, station in code if clock == (T + HOUR).isoformat()}
    assert at_t == {LATER: "remove_bikes 2 at +1h", EDGE: "remove_bikes 4 at +0h"}
    assert later == set(CROWD)


async def test_code_days_need_the_first_day_before_the_last(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    with pytest.raises(ValueError, match="comes after"):
        await score_code_days(
            session_factory,
            first_day=DAY,
            last_day=DAY - datetime.timedelta(days=1),
            out_dir=tmp_path,
            stations=[FULL],
        )


BIG = 52


async def test_code_days_follow_the_jobs_list_order(
    session_factory: SessionFactory, tmp_path: pathlib.Path, code_moves: CodeMoves
) -> None:
    """Six candidates at T. Five of the crowd are full at every level (chance 0.99) with
    3 riders expected; BIG is full only from the 0.50 level up (chance 0.50) with 30. The
    job's order, chance times riders expected, puts BIG first (15 against 2.97); chance
    first would put it last."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    stations = [*CROWD[:5], BIG]
    await _save_hours(
        session_factory, [station_hour(station, T, bikes=8, docks=2) for station in stations]
    )
    run = forecast_run(
        uuid.uuid4(), T, source=tables.Source.TIMESTRAL, run_kind=tables.RunKind.REPLAY
    )
    await save(session_factory, tables.ForecastRun, [run])
    crowd = {
        tables.Target.BIKES_AVAILABLE: [11.0] * 3,
        tables.Target.PICKUPS: [0.0] * 3,
        tables.Target.RETURNS: [1.0] * 3,
    }
    big = _flat_forecast(
        run,
        BIG,
        {
            tables.Target.BIKES_AVAILABLE: [5.0] * 3,
            tables.Target.PICKUPS: [0.0] * 3,
            tables.Target.RETURNS: [10.0] * 3,
        },
    )
    for row in big:
        if (
            row["target"] == tables.Target.BIKES_AVAILABLE
            and cast("decimal.Decimal", row["level"]) >= needs.MIDDLE
        ):
            row["value"] = 11.0
    await save(
        session_factory,
        tables.Forecast,
        big + [row for station in CROWD[:5] for row in _flat_forecast(run, station, crowd)],
    )

    await score_code_days(
        session_factory, first_day=DAY, last_day=DAY, out_dir=tmp_path, stations=stations
    )
    listed = [station for _, station in code_moves[0]]  # in the list's order
    assert listed[0] == BIG
    assert sorted(listed) == sorted(stations)


SKEW = 53
ZERO = (54, 55, 56, 57, 58)


async def _build_skew(session_factory: SessionFactory) -> None:
    """Save six candidates at T.

    Five ZERO stations are full now and Timestral sees them full at every level (chance
    0.99) with no riders: candidates, but no number of bikes helps, 0 bikes. SKEW holds
    3 of 20; at the 0.50 level and below its forecast is empty with 1 pick-up an hour, above
    it 5 bikes and 10 pick-ups: it could empty (chance 0.55). On the middle alone (1 an
    hour) it would need 0 bikes; code's sizing plays the weighted average of the levels,
    5.275 an hour: add 13 now.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    await _save_hours(
        session_factory,
        [
            station_hour(SKEW, T, bikes=3, docks=17),
            *(
                station_hour(SKEW, T + step * HOUR, pickups=5, bikes=0, docks=20)
                for step in (1, 2, 3)
            ),
            *(
                station_hour(station, T + step * HOUR, bikes=10, docks=0)
                for station in ZERO
                for step in range(4)
            ),
        ],
    )
    run = forecast_run(
        uuid.uuid4(), T, source=tables.Source.TIMESTRAL, run_kind=tables.RunKind.REPLAY
    )
    await save(session_factory, tables.ForecastRun, [run])
    skew = _flat_forecast(
        run,
        SKEW,
        {
            tables.Target.BIKES_AVAILABLE: [0.0] * 3,
            tables.Target.PICKUPS: [1.0] * 3,
            tables.Target.RETURNS: [0.0] * 3,
        },
    )
    for row in skew:
        if cast("decimal.Decimal", row["level"]) > needs.MIDDLE:
            row["value"] = {
                tables.Target.BIKES_AVAILABLE: 5.0,
                tables.Target.PICKUPS: 10.0,
                tables.Target.RETURNS: 0.0,
            }[cast("tables.Target", row["target"])]
    full = {
        tables.Target.BIKES_AVAILABLE: [11.0] * 3,
        tables.Target.PICKUPS: [0.0] * 3,
        tables.Target.RETURNS: [0.0] * 3,
    }
    await save(
        session_factory,
        tables.Forecast,
        skew + [row for station in ZERO for row in _flat_forecast(run, station, full)],
    )


async def test_code_days_size_by_the_jobs_own_rule_and_leave_needs_of_0_off(
    session_factory: SessionFactory, tmp_path: pathlib.Path, code_moves: CodeMoves
) -> None:
    await _build_skew(session_factory)
    await score_code_days(
        session_factory, first_day=DAY, last_day=DAY, out_dir=tmp_path, stations=[SKEW, *ZERO]
    )
    assert code_moves == [{(T.isoformat(), SKEW): "add_bikes 13 at +0h"}]


STUCK, UNPICKED, FULLNOW = 61, 62, 63


async def test_every_station_is_replayed_even_one_no_rung_moves(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Three stations at T, each with 10 docks.

    STUCK holds 5, Timestral sees it empty with 15 pick-ups in hour 1, and 15 come: code
    adds the 5 there's room for, and even then 5 find no bike. No move turns 10 away,
    code 5. UNPICKED holds 2 and has no forecast; 4 pick-ups come in hour 1. No rung
    picks it, so every rung turns 2 away. FULLNOW is full and stays full with no riders
    and no forecast: nobody is turned away.

    All stations: no move 10 + 2 = 12, code 5 + 2 = 7.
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
    run = forecast_run(
        uuid.uuid4(), T, source=tables.Source.TIMESTRAL, run_kind=tables.RunKind.REPLAY
    )
    await save(session_factory, tables.ForecastRun, [run])
    stuck = {
        tables.Target.BIKES_AVAILABLE: [0.0] * 3,
        tables.Target.PICKUPS: [15.0, 0.0, 0.0],
        tables.Target.RETURNS: [0.0] * 3,
    }
    await save(session_factory, tables.Forecast, _flat_forecast(run, STUCK, stuck))
    await score_code_days(
        session_factory,
        first_day=DAY,
        last_day=DAY,
        out_dir=tmp_path,
        stations=[STUCK, UNPICKED, FULLNOW],
    )

    days = {
        int(row["station_id"]): row
        for row in _rows(tmp_path / "whole_day.csv")
        if row["fill"] == "served_rate"
    }
    assert {station: float(row["code"]) for station, row in days.items()} == {
        STUCK: 5.0,
        UNPICKED: 2.0,
        FULLNOW: 0.0,
    }
    served = json.loads((tmp_path / "summary.json").read_text())["dev"]["fills"]["served_rate"]
    assert {rung: served[rung] for rung in ("no_move", "code")} == {"no_move": 12.0, "code": 7.0}


async def test_the_command_runs_the_jobs_own_list_and_takes_no_variant_flags(
    session_factory: SessionFactory,
    database_url: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _build_skew(session_factory)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [SKEW, *ZERO])
    day = DAY.isoformat()
    await asyncio.to_thread(evals_command.main, ["--code-days", day, day, "--out", str(tmp_path)])
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["label"] == f"code {day} to {day}"
    for gone in (["--order", "chance"], ["--sizing", "mean_flows"], ["--earlier-cap", "5"],
                 ["--drop-zero"]):  # fmt: skip
        with pytest.raises(SystemExit):
            evals_command.main(["--code-days", day, day, *gone, "--out", str(tmp_path)])


async def test_every_replay_and_sizing_runs_off_the_event_loop(
    session_factory: SessionFactory, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay and code's sizing are CPU work: none of it may run on the thread of the
    event loop."""
    loop_thread = threading.get_ident()
    threads: dict[str, set[int]] = {"play_slices": set(), "work_out": set()}
    for module, name in ((score, "play_slices"), (needs, "work_out")):
        real = getattr(module, name)

        def spy(*args: object, real: Any = real, name: str = name, **kwargs: object) -> object:
            threads[name].add(threading.get_ident())
            return real(*args, **kwargs)

        monkeypatch.setattr(module, name, spy)
    await _build_skew(session_factory)
    await score_code_days(
        session_factory, first_day=DAY, last_day=DAY, out_dir=tmp_path, stations=[SKEW, *ZERO]
    )
    assert all(threads.values())
    assert not any(loop_thread in found for found in threads.values())
