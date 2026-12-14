"""Saves Timestral's forecasts in the agent's tables: one run row, then its numbers.

A run and its forecast rows go in together, in one transaction, so a reader never
finds half a run. A run that fails leaves one row with status `failed` and no numbers.
"""

import datetime
import decimal
import uuid
from collections.abc import Collection, Sequence
from typing import Any, Final

import sqlalchemy.ext.asyncio

from velib import db
from velib.agent import tables
from velib.agent.timestral import forecaster, replay

# The name saved in `forecast_runs.model`.
MODEL_NAME: Final = "Timestral-209M"
# The forecaster's targets, as the tables name them.
_TARGETS: Final = tuple(tables.Target(target.value) for target in forecaster.Target)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def run_settings(groups: Collection[str], stations: int) -> dict[str, Any]:
    """What it takes to run a forecast again the same way; saved in `forecast_runs.settings`."""
    return {
        "model_repo": forecaster.MODEL_REPO,
        "model_revision": forecaster.MODEL_REVISION,
        "horizon_hours": tables.MAX_HOURS_AHEAD,
        "levels": [str(level) for level in tables.LEVELS],
        "symmetric_averaging": forecaster.SYMMETRIC_AVERAGING,
        "covariate_groups": sorted(groups),
        "stations": stations,
    }


def forecast_rows(
    forecast_run_id: uuid.UUID,
    result: forecaster.Forecast,
    run_kind: tables.RunKind,
    levels: Sequence[decimal.Decimal] = tables.LEVELS,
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


async def forecast_and_save_night(
    session_factory: SessionFactory,
    model: forecaster.QuantileModel,
    station_ids: Sequence[int],
    plan_date: datetime.date,
    run_kind: tables.RunKind,
    label: str | None = None,
) -> uuid.UUID:
    """Forecast the plan night `plan_date` and save the run; returns its `forecast_run_id`.

    A live run and a replay of a past night go the same way; only `run_kind` and
    `label` differ. If the forecast fails, a `failed` run row is saved and the error
    is raised again.
    """
    run: dict[str, Any] = {
        "forecast_run_id": uuid.uuid4(),
        "source": tables.Source.TIMESTRAL,
        "model": MODEL_NAME,
        "settings": run_settings(forecaster.DEFAULT_GROUPS, len(station_ids)),
        "as_of": replay.plan_run_clock(plan_date),
        "run_kind": run_kind,
        "label": label,
        "started_at": datetime.datetime.now(datetime.UTC),
    }
    try:
        result = await replay.forecast_night(session_factory, model, station_ids, plan_date)
    except Exception:
        async with session_factory.begin() as session:
            await db.upsert(
                session, tables.ForecastRun, [_ended(run, tables.ForecastRunStatus.FAILED)]
            )
        raise
    async with session_factory.begin() as session:
        await db.upsert(session, tables.ForecastRun, [_ended(run, tables.ForecastRunStatus.OK)])
        await db.upsert(
            session, tables.Forecast, forecast_rows(run["forecast_run_id"], result, run_kind)
        )
    return run["forecast_run_id"]


def _ended(run: dict[str, Any], status: tables.ForecastRunStatus) -> dict[str, Any]:
    """The run row as it stands when the run is over."""
    return {**run, "finished_at": datetime.datetime.now(datetime.UTC), "status": status}
