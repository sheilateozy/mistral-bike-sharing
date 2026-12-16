"""Code against averages on whole development days, from saved Timestral forecasts, no agent.

The world: Paris day 2 Dec 2026, with one Timestral run, at T = 08:00 UTC. Station FULL
holds 8 of 10, and its forecast (every one of the 21 levels the same) has riders
(pick-ups, returns) of (1, 4), (0, 3), (5, 0): 11, 14, 9 bikes, full at step 1. Code's
own steps list it: remove 4 now. The real riders are the same, so no move turns away 4,
code 0. There are no usual flows, so the averages rung makes no move: 4. Station CALM
holds 5 of 10 with no riders and isn't listed. No other clock of the day has a forecast run.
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
import sqlalchemy

from tests.agent_evals.test_score import _rows, _save_hours
from tests.agent_rows import (
    HOUR,
    SessionFactory,
    forecast_run,
    save,
    save_calendar,
    station_hour,
    utc,
)
from velib.agent import tables
from velib.agent.evals import __main__ as evals_command
from velib.agent.evals import rungs, score, sizing
from velib.agent.evals.replay import HourRiders
from velib.agent.evals.score import score_code_days
from velib.agent.job import inputs, needs
from velib.agent.job.settings import job_settings
from velib.models import StationHour

T = utc(12, 2, 8)
FULL, CALM = 41, 42
DAY = datetime.date(2026, 12, 2)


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


async def test_code_from_saved_forecasts_is_scored_against_averages_on_the_same_stations(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await _build(session_factory)
    await score_code_days(
        session_factory, first_day=DAY, last_day=DAY, out_dir=tmp_path, stations=[FULL, CALM]
    )

    rows = {
        (int(row["station_id"]), row["fill"], row["rung"]): row
        for row in _rows(tmp_path / "decisions.csv")
    }
    assert {key[0] for key in rows} == {FULL}
    assert rows[FULL, "served_rate", "code"]["move"] == "remove_bikes 4 at +0h"
    assert rows[FULL, "served_rate", "code"]["source"] == "code"
    assert {
        rung: float(rows[FULL, "served_rate", rung]["turned_away"])
        for rung in ("no_move", "averages", "code")
    } == {"no_move": 4.0, "averages": 4.0, "code": 0.0}
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert (
        summary["label"] == "code 2026-12-02 to 2026-12-02, chance_times_riders order, code sizing"
    )
    # Of the day's 24 clocks, the last 2 (21:00 and 22:00 UTC) run past Paris midnight and
    # are left out; 21 of the other 22 have no forecast run.
    assert (summary["clocks_without_forecast"], summary["clocks_past_the_last_day"]) == (21, 2)
    # Code against averages on both stations at T: FULL -4, CALM (unpicked by both) 0.
    every = summary["dev"]["fills"]["served_rate"]["all_stations"]
    step = every["code_minus_averages"]
    assert (step["mean"], step["better"], step["same"], step["days_better"]) == (-2.0, 1, 1, 1)
    by_hour = every["code_minus_averages_by"]["paris_hour"]
    assert by_hour == {"9": {"decisions": 2, "mean": -2.0, "better": 1, "worse": 0, "same": 1}}
    assert every["rungs"]["code"]["share_of_ceiling"] == 1.0
    report = (tmp_path / "report.md").read_text()
    assert "Code minus averages by paris hour" in report
    assert "| 9 | 2 | -2.00 | 1 / 0 / 1 |" in report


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
            tables.Target.RETURNS: [0.0] * 3,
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
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Parity: the eval's decided list is exactly the job's own `needs.work_out` and
    `needs.need_list` on the saved runs, station for station and move for move."""
    await _build_two_clocks(session_factory)
    stations = [LATER, EDGE, *CROWD]
    await score_code_days(
        session_factory, first_day=DAY, last_day=DAY, out_dir=tmp_path, stations=stations
    )
    decided = [
        (row["clock"], int(row["station_id"]), row["code_move"])
        for row in _rows(tmp_path / "decisions.csv")
        if row["fill"] == "served_rate" and row["rung"] == "code"
    ]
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
    assert len(expected) == 7  # LATER at T, the six CROWD stations at T + 1h


async def test_code_days_use_the_jobs_threshold_list_and_deadlines(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The job's settings (threshold 0.01), its list and its deadline rule, end to end.

    At T: LATER (5 of 10, usual returns 3 then 4) is forecast at 8 then 12: full at step 2,
    so the deadline is the start of hour 2 (+1h), and removing 2 then keeps it at 10.
    EDGE (5 of 10) is full only at the 0.99 level of step 1: listed at the job's
    threshold 0.01 (full at level 1 - 0.01), not at 0.50. At T + 1h: six stations of the
    crowd, all alike and full at step 1, are candidates: the job lists all six, and the
    earlier design (first 5) keeps the 5 lowest ids.
    """
    await _build_two_clocks(session_factory)

    found = {}
    for cap in (None, 5):
        out = tmp_path / str(cap)
        await score_code_days(
            session_factory,
            first_day=DAY,
            last_day=DAY,
            out_dir=out,
            stations=[LATER, EDGE, *CROWD],
            earlier_cap=cap,
        )
        found[cap] = {
            (row["clock"], int(row["station_id"])): row["code_move"]
            for row in _rows(out / "decisions.csv")
            if row["fill"] == "served_rate" and row["rung"] == "code"
        }
    for cap, code in found.items():
        at_t = {station: move for (clock, station), move in code.items() if clock == T.isoformat()}
        later = {station for clock, station in code if clock == (T + HOUR).isoformat()}
        if cap is None:
            # The job's list: every need above 0 bikes, with no cap. EDGE is a candidate,
            # but no number of bikes helps, so it is left off.
            assert at_t == {LATER: "remove_bikes 2 at +1h"}
            assert later == set(CROWD)
        else:
            # The earlier design: the first 5 candidates, a 0-bike need listed as no move.
            assert at_t == {LATER: "remove_bikes 2 at +1h", EDGE: "no move"}
            assert later == set(CROWD[:5])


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


async def test_code_days_follow_the_jobs_list_order_and_can_run_the_old_one(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Six candidates at T for a list of 5. Five of the crowd are full at every level
    (chance 0.99) with 3 riders expected; BIG is full only from the 0.50 level up
    (chance 0.50) with 30. The job's order, chance times riders expected, puts BIG first
    (15 against 2.97); the old order, chance first, leaves it sixth and off the list."""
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

    listed = {}
    for order in (None, "chance"):
        out = tmp_path / str(order)
        await score_code_days(
            session_factory,
            first_day=DAY,
            last_day=DAY,
            out_dir=out,
            stations=stations,
            order=order,
            earlier_cap=5,  # the job's list has no cap: a cap shows which comes first
        )
        listed[order] = {int(row["station_id"]) for row in _rows(out / "decisions.csv")}
    assert BIG in listed[None]
    assert listed["chance"] == set(CROWD[:5])


SKEW = 53
ZERO = (54, 55, 56, 57, 58)


async def _build_skew(session_factory: SessionFactory) -> None:
    """Save six candidates at T, for a list in the old order (chance first), 5 places.

    Five ZERO stations are full now and Timestral sees them full at every level (chance
    0.99) with no riders: listed first, but no number of bikes helps, 0 bikes. SKEW holds
    3 of 20; at the 0.50 level and below its forecast is empty with 1 pick-up an hour, above
    it 5 bikes and 10 pick-ups: it could empty (chance 0.55), so it comes sixth. Code sizes
    it on the middle, 1 an hour: 0 bikes. Mean flows size it on 5.29 an hour, code's
    weighted average on 5.275: add 13 now either way. In the earlier design (first 5),
    dropping needs of 0 bikes before the 5 are taken lets SKEW onto the list, if its own
    sizing gives it a number; the job's list holds every need above 0 anyway.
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


async def test_code_days_can_size_with_a_variant_and_drop_needs_of_0_bikes(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await _build_skew(session_factory)
    listed = {}
    runs = (
        ("earlier_middle", 5, False),
        ("mean_flows", 5, False),
        ("mean_flows", 5, True),
        ("code", None, False),
    )
    for rule, cap, drop_zero in runs:
        out = tmp_path / f"{rule}-{cap}-{drop_zero}"
        summary = await score_code_days(
            session_factory,
            first_day=DAY,
            last_day=DAY,
            out_dir=out,
            stations=[SKEW, *ZERO],
            order="chance",
            sizing=rule,
            earlier_cap=cap,
            drop_zero=drop_zero,
        )
        assert rule in summary["label"]
        listed[rule, cap, drop_zero] = {
            int(row["station_id"]): row["code_move"]
            for row in _rows(out / "decisions.csv")
            if row["fill"] == "served_rate" and row["rung"] == "code"
        }
    assert listed["earlier_middle", 5, False] == dict.fromkeys(ZERO, "no move")
    assert listed["mean_flows", 5, False] == dict.fromkeys(ZERO, "no move")
    assert listed["mean_flows", 5, True] == {SKEW: "add_bikes 13 at +0h"}
    assert listed["code", None, False] == {SKEW: "add_bikes 13 at +0h"}
    with pytest.raises(ValueError, match="no decision"):
        await score_code_days(  # the job's list on the middle: every need is 0
            session_factory,
            first_day=DAY,
            last_day=DAY,
            out_dir=tmp_path / "none",
            stations=[SKEW, *ZERO],
            sizing="earlier_middle",
        )
    with pytest.raises(ValueError, match="goes with earlier_cap"):
        await score_code_days(
            session_factory,
            first_day=DAY,
            last_day=DAY,
            out_dir=tmp_path / "none",
            stations=[SKEW, *ZERO],
            drop_zero=True,
        )


STUCK, UNPICKED, FULLNOW = 61, 62, 63


async def test_hindsight_plays_every_station_and_its_own_losses_set_the_share(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Three stations at T, each with 10 docks.

    STUCK holds 5, Timestral sees it empty with 15 pick-ups in hour 1, and 15 come: code
    adds the 5 there's room for, and even then 5 find no bike. No move turns 10 away,
    code 5, hindsight (add 5) 5. UNPICKED holds 2 and has no forecast; 4 pick-ups come in
    hour 1. No rung picks it, so every rung turns 2 away, but hindsight adds 2: 0.
    FULLNOW is full and stays full with no riders, as its usual hours say: the averages
    rung finds it a candidate, but no number of bikes helps, so like code's list it
    leaves it off: no move and no flag.

    All stations: no move 10 + 2 = 12, code 5 + 2 = 7, hindsight 5 + 0 = 5, so code saves
    5 of hindsight's 7. The same stations (STUCK alone): code saves 5 of hindsight's 5.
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
            # FULLNOW's usual hours, the day before: full, nobody came.
            *(station_hour(FULLNOW, utc(12, 1, hour), bikes=10, docks=0) for hour in (9, 10, 11)),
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

    every = {
        int(row["station_id"]): row
        for row in _rows(tmp_path / "all_stations.csv")
        if row["fill"] == "served_rate"
    }
    assert (every[UNPICKED]["hindsight_move"], float(every[UNPICKED]["hindsight"])) == (
        "add_bikes 2 at +0h",
        0.0,
    )
    assert (every[STUCK]["hindsight_move"], float(every[STUCK]["hindsight"])) == (
        "add_bikes 5 at +0h",
        5.0,
    )
    served = json.loads((tmp_path / "summary.json").read_text())["dev"]["fills"]["served_rate"]
    shares = {
        rung: row["share_of_ceiling"] for rung, row in served["all_stations"]["rungs"].items()
    }
    assert (shares["code"], shares["hindsight"]) == (5 / 7, 1.0)
    assert served["rungs"]["code"]["share_of_ceiling"] == 1.0
    averages = {int(row["station_id"]): row for row in _rows(tmp_path / "averages.csv")}
    assert set(averages) == set()
    deadline = json.loads((tmp_path / "summary.json").read_text())["dev"]["deadline"]
    assert deadline["averages"]["flags"] == 0


async def test_the_command_passes_the_order_the_sizing_and_dropping_on(
    session_factory: SessionFactory,
    database_url: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _build_skew(session_factory)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [SKEW, *ZERO])
    day = DAY.isoformat()
    flags = ["--order", "chance", "--sizing", "mean_flows", "--earlier-cap", "5", "--drop-zero"]
    await asyncio.to_thread(
        evals_command.main, ["--code-days", day, day, *flags, "--out", str(tmp_path)]
    )
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["label"] == (
        f"code {day} to {day}, chance order, mean_flows sizing, earlier design: first 5,"
        " needs of 0 bikes dropped"
    )
    for wrong in (["--sizing", "mean_flows"], ["--earlier-cap", "5"], ["--drop-zero"]):
        with pytest.raises(SystemExit):
            evals_command.main(["--label", "x", *wrong, "--out", str(tmp_path)])
    with pytest.raises(SystemExit):  # the job's list already drops needs of 0
        evals_command.main(["--code-days", day, day, "--drop-zero", "--out", str(tmp_path)])


async def test_every_replay_and_sizing_runs_off_the_event_loop(
    session_factory: SessionFactory, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hindsight's search and the sizing variants are CPU work: none of it may run on the
    thread of the event loop."""
    loop_thread = threading.get_ident()
    threads: dict[str, set[int]] = {"hindsight": set(), "bikes": set()}
    for module, name in ((rungs, "hindsight"), (sizing, "bikes")):
        real = getattr(module, name)

        def spy(*args: object, real: Any = real, name: str = name, **kwargs: object) -> object:
            threads[name].add(threading.get_ident())
            return real(*args, **kwargs)

        monkeypatch.setattr(module, name, spy)
    await _build_skew(session_factory)
    await score_code_days(
        session_factory,
        first_day=DAY,
        last_day=DAY,
        out_dir=tmp_path,
        stations=[SKEW, *ZERO],
        order="chance",
        sizing="mean_flows",
    )
    assert all(threads.values())
    assert not any(loop_thread in found for found in threads.values())


async def test_code_days_can_size_on_the_larger_of_the_middle_and_the_usual(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """SKEW's middle pick-ups are 1 an hour, but its usual pick-ups (the day before, at
    the same Paris hours) are 6: the floor plays 6 an hour, and 3 + x - 18 >= 0 needs 15."""
    await _build_skew(session_factory)
    await _save_hours(
        session_factory,
        [
            station_hour(SKEW, utc(12, 1, hour), pickups=6, bikes=5, docks=15)
            for hour in (9, 10, 11)
        ],
    )
    await score_code_days(
        session_factory,
        first_day=DAY,
        last_day=DAY,
        out_dir=tmp_path,
        stations=[SKEW, *ZERO],
        order="chance",
        sizing="usual_floor",
    )
    moves = {
        int(row["station_id"]): row["code_move"]
        for row in _rows(tmp_path / "decisions.csv")
        if row["fill"] == "served_rate" and row["rung"] == "code"
    }
    assert moves == {SKEW: "add_bikes 15 at +0h"}


async def test_the_usual_hours_ahead_match_the_kind_of_day_and_need_all_3_hours(
    session_factory: SessionFactory,
) -> None:
    """The clock is Saturday 28 Nov 08:00 UTC: its 3 hours end at 09, 10 and 11 UTC.

    SKEW's history has a Saturday (21 Nov, 20 pick-ups an hour) and a Friday (27 Nov, 6
    an hour) at those hours: a weekend clock reads the Saturday, and never the 100 an hour
    of the hours after the clock. GAP has the same Saturday but for its last hour, so it
    has no usual value at all (code's own sizing), not a list of 2 hours or a filled-in
    hour. NO_PICKUPS was empty and NO_RETURNS full for a whole hour, so that side has no
    usual value: either side missing is None too. A clock whose hours run past the
    calendar has no usual value at all.
    """
    gap, no_pickups, no_returns = 59, 60, 61
    seen_all_hour = {"readings_got": 60}
    await save_calendar(session_factory, datetime.date(2026, 11, 20), 9)
    await _save_hours(
        session_factory,
        [
            *(station_hour(SKEW, utc(11, 21, hour), pickups=20) for hour in (9, 10, 11)),
            *(station_hour(SKEW, utc(11, 27, hour), pickups=6) for hour in (9, 10, 11)),
            *(station_hour(SKEW, utc(11, 28, hour), pickups=100) for hour in (9, 10, 11)),
            *(station_hour(gap, utc(11, 21, hour), pickups=20) for hour in (9, 10)),
            *(
                station_hour(station, utc(11, 21, hour), pickups=20)
                for hour in (9, 10, 11)
                for station in (no_pickups, no_returns)
            ),
        ],
    )
    async with session_factory() as session, session.begin():
        for station, side in ((no_pickups, "readings_empty"), (no_returns, "readings_full")):
            await session.execute(
                sqlalchemy.update(StationHour)
                .where(StationHour.station_id == station, StationHour.ts == utc(11, 21, 10))
                .values({side: 60, **seen_all_hour})
            )
    async with session_factory() as session:
        found = await score.usual_ahead(
            session, [SKEW, gap, no_pickups, no_returns], utc(11, 28, 8)
        )
        past_the_calendar = await score.usual_ahead(session, [SKEW], utc(11, 28, 23))
    assert found == {
        SKEW: [HourRiders(20.0, 0.0)] * 3,
        gap: None,
        no_pickups: None,
        no_returns: None,
    }
    assert past_the_calendar == {SKEW: None}


async def test_code_days_write_the_observed_score_of_codes_list_and_averages(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """SKEW was really empty all through its 3 hours after T: on the job's list (mean
    flows), code's one flag (add 13) is a true flag. In the earlier design (first 5, on
    the middle), code lists only the five ZERO stations at 0 bikes: no flag, but 5 listed
    at all, and none of them was stuck full, so all 5 would be false flags."""
    await _build_skew(session_factory)
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.update(StationHour)
            .where(StationHour.station_id == SKEW, StationHour.ts > T)
            .values(readings_empty=60, readings_got=60)
        )
    found = {}
    for rule, cap in (("mean_flows", None), ("earlier_middle", 5)):
        summary = await score_code_days(
            session_factory,
            first_day=DAY,
            last_day=DAY,
            out_dir=tmp_path / rule,
            stations=[SKEW, *ZERO],
            order="chance",
            sizing=rule,
            earlier_cap=cap,
        )
        found[rule] = summary["observed"]
        written = json.loads((tmp_path / rule / "summary.json").read_text())
        assert written["observed"]["code"]["flags"] == found[rule]["code"]["flags"]
    mean, middle = found["mean_flows"], found["earlier_middle"]
    assert (mean["code"]["flags"], mean["code"]["flags_true"]) == (1, 1)
    assert mean["code"]["precision"]["value"] == 1.0
    assert mean["code"]["stuck_share"]["value"] == 1.0
    assert middle["code"]["flags"] == 0
    assert (middle["code_listed_at_all"]["flags"], middle["code_listed_at_all"]["flags_false"]) == (
        5,
        5,
    )
    assert {"averages", "code_minus_averages", "matched"} <= middle.keys()
    assert {"code", "averages", "code_minus_averages"} <= middle["matched"].keys()


@pytest.mark.parametrize(
    "unfit", [{"flow_marks": 3}, {"marks_out_of_service": 1}, {"is_dead": True}]
)
async def test_an_hour_not_fit_to_score_leaves_the_observed_flag_out(
    session_factory: SessionFactory, tmp_path: pathlib.Path, unfit: dict[str, object]
) -> None:
    """SKEW's flag (add 13, on mean flows) looks at its 3 hours after T: with one of them
    not fit to score, the flag isn't scored at all."""
    await _build_skew(session_factory)
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.update(StationHour)
            .where(StationHour.station_id == SKEW, StationHour.ts > T)
            .values(readings_empty=60, readings_got=60)
        )
        await session.execute(
            sqlalchemy.update(StationHour)
            .where(StationHour.station_id == SKEW, StationHour.ts == T + 2 * HOUR)
            .values(unfit)
        )
    summary = await score_code_days(
        session_factory,
        first_day=DAY,
        last_day=DAY,
        out_dir=tmp_path,
        stations=[SKEW, *ZERO],
        order="chance",
        sizing="mean_flows",
    )
    code = summary["observed"]["code"]
    assert (code["flags"], code["flags_unscored"]) == (0, 1)
