"""Forecasts for a plan night, past or present, as of the nightly plan's run time."""

import asyncio
import datetime
import zoneinfo
from collections.abc import Sequence
from typing import Final

import sqlalchemy.ext.asyncio

from velib.agent.timestral.forecaster import Forecast, QuantileModel, forecast
from velib.agent.timestral.inputs import build_inputs

PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
# The nightly plan runs at 01:30 Paris time, for the Paris day that has just begun.
PLAN_RUN_TIME: Final = datetime.time(1, 30)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


def plan_run_clock(plan_date: datetime.date) -> datetime.datetime:
    """The moment the plan for the Paris day `plan_date` is made, in UTC."""
    in_paris = datetime.datetime.combine(plan_date, PLAN_RUN_TIME, tzinfo=PARIS)
    return in_paris.astimezone(datetime.UTC)


async def forecast_night(
    session_factory: SessionFactory,
    model: QuantileModel,
    station_ids: Sequence[int],
    plan_date: datetime.date,
) -> Forecast:
    """The forecast the plan for `plan_date` is drafted from: 24 hours from 01:30 Paris.

    Uses only what was known at that moment, so it gives the same answer on the
    night itself and in a replay later. The database session is closed before the
    model runs, and the model runs in a thread, so neither holds the other up.
    """
    async with session_factory() as session:
        inputs = await build_inputs(session, station_ids, plan_run_clock(plan_date))
    return await asyncio.to_thread(forecast, model, inputs)
