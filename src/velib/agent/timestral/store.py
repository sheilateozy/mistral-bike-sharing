"""What a Timestral run saves: its model's name, and its numbers as `forecasts` rows.

The hourly forecast job (`velib.agent.timestral.hourly`) writes the run row and
these rows together, in one transaction, so a reader never finds half a run.
"""

import decimal
import uuid
from collections.abc import Sequence
from typing import Any, Final

from velib.agent import tables
from velib.agent.timestral import forecaster

# The name saved in `forecast_runs.model`.
MODEL_NAME: Final = "Timestral-209M"
# The forecaster's targets, as the tables name them.
_TARGETS: Final = tuple(tables.Target(target.value) for target in forecaster.Target)


def forecast_rows(
    forecast_run_id: uuid.UUID,
    result: forecaster.Forecast,
    run_kind: tables.RunKind,
    *,
    levels: Sequence[decimal.Decimal],
) -> list[dict[str, Any]]:
    """One `forecasts` row for each station, target, hour and level of `result`.

    `levels` are the levels `result` was asked for, in the same order.

    `hours_ahead` is 1 for the first hour forecast: the hour straight after the
    last one that had ended at the run's clock.
    """
    return [
        {
            "forecast_run_id": forecast_run_id,
            "source": tables.Source.TIMESTRAL,
            "as_of": result.as_of,
            "run_kind": run_kind,
            "station_id": station_id,
            "target": target,
            "target_ts": target_ts,
            "hours_ahead": hour + 1,
            "level": level,
            "value": float(result.values[station, kind, hour, place]),
        }
        for station, station_id in enumerate(result.station_ids)
        for kind, target in enumerate(_TARGETS)
        for hour, target_ts in enumerate(result.target_hours)
        for place, level in enumerate(levels)
    ]
