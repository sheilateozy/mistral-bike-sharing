"""A small world for the job's tests: three stations, their hours, and Timestral runs at 21 levels.

At the clock (1 Dec 2026, 13:00 UTC, 14:00 in Paris):
- station FILLS is nearly full and its forecast reaches full: on the need list only;
- station SURGE had a burst of pick-ups in the hour ending at the clock, well above
  the range forecast three hours before: an anomaly fires there, and not the hour before;
- station BOTH is nearly empty, forecast to empty, and had the same burst: both lists;
- station CALM is on neither list.
"""

import datetime
import decimal
import uuid
from typing import Any

from tests.support.agent_rows import (
    HOUR,
    SessionFactory,
    save,
    save_calendar,
    station_hour,
    utc,
)
from velib.agent import tables
from velib.shared.database_tables import Station, StationHour

CLOCK = utc(12, 1, 13)
FILLS, SURGE, BOTH, CALM = 101, 102, 103, 104
STATIONS = (FILLS, SURGE, BOTH, CALM)
NAMES = {FILLS: "Fills Street", SURGE: "Surge Square", BOTH: "Both Bridge", CALM: "Calm Corner"}
# Vélib' codes start with the arrondissement; BOTH's, 21..., is a suburb's.
CODES = {FILLS: "6022", SURGE: "18020", BOTH: "21010", CALM: "4107"}
DOCKS = 20


def levels(middle: float, spread: float) -> dict[decimal.Decimal, float]:
    """21 levels around `middle`, from middle - spread at 0.01 to middle + spread at 0.99, linear."""
    return {
        knot: max(
            0.0, middle + spread * float((knot - decimal.Decimal("0.50")) / decimal.Decimal("0.49"))
        )
        for knot in tables.KNOTS
    }


# Per station: (bike count middles for steps 1-3, pick-up middle, return middle).
_SHAPE = {
    FILLS: ((18.0, 19.5, 20.0), 1.0, 4.0),
    SURGE: ((10.0, 10.0, 10.0), 2.0, 2.0),
    BOTH: ((2.0, 0.5, 0.0), 4.0, 1.0),
    CALM: ((10.0, 10.0, 10.0), 2.0, 2.0),
}
_BIKES_NOW = {FILLS: 17, SURGE: 10, BOTH: 3, CALM: 10}


def _run(as_of: datetime.datetime, *, live: bool = False) -> dict[str, Any]:
    """A finished Timestral run made at `as_of`, with an id fixed by its clock and kind."""
    kind = tables.RunKind.LIVE if live else tables.RunKind.REPLAY
    return {
        "forecast_run_id": uuid.uuid5(uuid.NAMESPACE_URL, f"scene-{kind}-{as_of.isoformat()}"),
        "source": tables.Source.TIMESTRAL,
        "model": "timestral-test",
        "settings": {},
        "as_of": as_of,
        "run_kind": kind,
        "label": None if live else "scene",
        "started_at": as_of,
        "finished_at": as_of,
        "status": tables.ForecastRunStatus.OK,
    }


def _forecast_rows(run: dict[str, Any]) -> list[dict[str, Any]]:
    """Every row of `run`: each station, target, step 1 to 3 and level, from `_SHAPE`."""
    rows = []
    for station_id, (counts, pickups, returns) in _SHAPE.items():
        for step in (1, 2, 3):
            per_target = {
                tables.Target.BIKES_AVAILABLE: levels(counts[step - 1], 3.0),
                tables.Target.PICKUPS: levels(pickups, 1.5),
                tables.Target.RETURNS: levels(returns, 1.5),
            }
            for target, by_level in per_target.items():
                rows += [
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
                    for level, value in by_level.items()
                ]
    return rows


async def save_forecast(
    session_factory: SessionFactory, as_of: datetime.datetime, *, live: bool = False
) -> None:
    """Save the Timestral run made at `as_of`, with every row."""
    run = _run(as_of, live=live)
    await save(session_factory, tables.ForecastRun, [run])
    await save(session_factory, tables.Forecast, _forecast_rows(run))


async def build(
    session_factory: SessionFactory, *, forecast_at_clock: bool = True, live: bool = False
) -> None:
    """Save the scene: stations, a month of calendar, hours up to the clock, and the runs.

    `live` makes the runs live ones, as the live job reads them; else they are a replay's.
    """
    await save_calendar(session_factory, datetime.date(2026, 11, 1), 40)
    await save(
        session_factory,
        Station,
        [
            {
                "station_id": station_id,
                "station_code": CODES[station_id],
                "name": NAMES[station_id],
                "latitude": 48.85 + station_id / 1000,
                "longitude": 2.35,
                "capacity": DOCKS,
                "listed_at": CLOCK,
            }
            for station_id in STATIONS
        ],
    )
    hours = []
    for station_id in STATIONS:
        for back in range(48, -1, -1):
            ts = CLOCK - back * HOUR
            burst = station_id in (SURGE, BOTH) and back == 0
            bikes = _BIKES_NOW[station_id]
            hours.append(
                station_hour(
                    station_id,
                    ts,
                    pickups=15 if burst else 2,
                    returns=2,
                    bikes=bikes,
                    docks=DOCKS - bikes,
                )
            )
    await save(session_factory, StationHour, hours)
    clocks = [CLOCK - 4 * HOUR, CLOCK - 3 * HOUR]
    if forecast_at_clock:
        clocks.append(CLOCK)
    for as_of in clocks:
        await save_forecast(session_factory, as_of, live=live)
