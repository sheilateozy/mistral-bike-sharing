"""Code against averages on whole development days, from saved Timestral forecasts, no agent.

The world: Paris day 2 Dec 2026, with one Timestral run, at T = 08:00 UTC. Station FULL
holds 8 of 10, and its forecast (every one of the 21 levels the same) has riders
(pick-ups, returns) of (1, 4), (0, 3), (5, 0): 11, 14, 9 bikes, full at step 1. Code's
own steps list it: remove 4 now. The real riders are the same, so no move turns away 4,
code 0. There are no usual flows, so the averages rung makes no move: 4. Station CALM
holds 5 of 10 with no riders and isn't listed. No other clock of the day has a forecast run.
"""

import datetime
import json
import pathlib
import uuid

import pytest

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
from velib.agent.evals.score import score_code_days

T = utc(12, 2, 8)
FULL, CALM = 41, 42
DAY = datetime.date(2026, 12, 2)


def _flat_forecast(
    run: dict[str, object], station_id: int, values: dict[str, list[float]]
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
            "target_ts": T + step * HOUR,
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
    assert summary["label"] == "code 2026-12-02 to 2026-12-02"
    # Of the day's 24 clocks, the last 2 (21:00 and 22:00 UTC) run past Paris midnight and
    # are left out; 21 of the other 22 have no forecast run.
    assert (summary["clocks_without_forecast"], summary["clocks_past_the_last_day"]) == (21, 2)
    step = summary["dev"]["fills"]["served_rate"]["steps"]["code_minus_averages"]
    assert (step["mean"], step["better"], step["days_better"]) == (-4.0, 1, 1)
    by_hour = summary["dev"]["fills"]["served_rate"]["steps_by"]["code_minus_averages"][
        "paris_hour"
    ]
    assert by_hour == {"9": {"decisions": 1, "mean": -4.0, "better": 1, "worse": 0, "same": 0}}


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
