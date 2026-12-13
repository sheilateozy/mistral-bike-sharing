"""The rules-based forecast every other forecast is compared with.

It has one rule: tomorrow looks like the same hour on the same kind of day. The
forecast for a station and an hour is the mean of that station's model-ready
count in that Paris clock hour, over every past day of the same kind (a working
day, or a weekend day or public holiday). It reads no weather.

The plan code uses these numbers exactly as it uses any other forecast, so a
plan built on them shows what a plan is worth with no forecasting model at all.
"""

import datetime
import uuid
from collections.abc import Callable, Sequence

import sqlalchemy.ext.asyncio

from velib import db
from velib.agent import readers
from velib.agent.tables import (
    MAX_HOURS_AHEAD,
    MIDDLE,
    Forecast,
    ForecastRun,
    ForecastRunStatus,
    RunKind,
    Source,
    Target,
)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

MODEL = "same_hour_same_kind_of_day"
TARGETS = (Target.PICKUPS, Target.RETURNS)


async def write_baseline_forecast(
    session_factory: SessionFactory,
    *,
    station_ids: Sequence[int],
    as_of: datetime.datetime,
    run_kind: RunKind,
    label: str | None,
    clock: Callable[[], datetime.datetime],
) -> uuid.UUID:
    """Forecast pickups and returns for the 24 hours after `as_of` and save the run; returns its id.

    Only hours stamped at or before `as_of` are used. Each station, target and
    hour gets one row at the middle level. An hour that history has never seen
    on that kind of day gets no row. `clock` gives the wall-clock time, for the
    run's own start and finish stamps; nothing else reads it. The run and its
    rows are saved in one transaction. Database errors propagate.
    """
    started_at = clock()
    run_id = uuid.uuid4()
    last_ended = readers.last_hour_end(as_of)
    hour_ends = [last_ended + step * readers.HOUR for step in range(1, MAX_HOURS_AHEAD + 1)]
    async with session_factory() as session, session.begin():
        usual = await readers.usual_hours(session, station_ids, as_of)
        calendar = await readers.calendar_hours(session, hour_ends)
        rows = []
        for station_id in station_ids:
            for hours_ahead, hour_end in enumerate(hour_ends, start=1):
                hour = calendar[hour_end]
                riders = usual.get((station_id, hour.paris_hour, hour.working_day))
                if riders is None:
                    continue
                values = {Target.PICKUPS: riders.pickups, Target.RETURNS: riders.returns}
                rows += [
                    {
                        "forecast_run_id": run_id,
                        "source": Source.BASELINE,
                        "as_of": as_of,
                        "run_kind": run_kind,
                        "station_id": station_id,
                        "target": target,
                        "target_ts": hour_end,
                        "hours_ahead": hours_ahead,
                        "level": MIDDLE,
                        "value": values[target],
                    }
                    for target in TARGETS
                    if values[target] is not None
                ]
        await db.upsert(
            session,
            ForecastRun,
            [
                {
                    "forecast_run_id": run_id,
                    "source": Source.BASELINE,
                    "model": MODEL,
                    "settings": {
                        "targets": list(TARGETS),
                        "hours": MAX_HOURS_AHEAD,
                        "levels": [str(MIDDLE)],
                    },
                    "as_of": as_of,
                    "run_kind": run_kind,
                    "label": label,
                    "started_at": started_at,
                    "finished_at": clock(),
                    "status": ForecastRunStatus.OK,
                }
            ],
        )
        await db.upsert(session, Forecast, rows)
    return run_id
