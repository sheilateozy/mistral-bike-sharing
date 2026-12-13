"""Writing a night's plans: each station's facts and its forecast become one saved draft.

`plan.py` does the arithmetic. This file reads what it needs "as of" the plan's
clock, and saves the result: one `agent.plans` row per station and, for a
station that was planned, its turned-away curve in `agent.plan_curves`.

The review columns are left for the LLM review to fill. The one exception is a
station that needs no review (shut or silent): code is the last word there, so
its final move and reason are written here.
"""

import datetime
import decimal
import uuid
from collections.abc import Mapping, Sequence

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib import db
from velib.agent import plan, readers
from velib.agent.tables import (
    MIDDLE,
    DraftRule,
    Forecast,
    ForecastRun,
    ForecastRunStatus,
    Plan,
    PlanCurve,
    Review,
    RunKind,
    StationState,
    Target,
)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
# One station's forecast: (level, target) -> hour end -> value.
type _Forecast = Mapping[tuple[decimal.Decimal, str], Mapping[datetime.datetime, float]]

# The two levels the anchors are built from.
LOW = decimal.Decimal("0.25")
HIGH = decimal.Decimal("0.75")

_NO_REVIEW_REASONS = {
    DraftRule.SHUT: "No truck: the station was flagged out of service at the plan's clock.",
    DraftRule.SILENT: "No truck: the station was not reporting at the plan's clock.",
}


class CannotPlan(Exception):
    """The night's plans cannot be built from what was given. Nothing was saved."""


async def write_plans(
    session_factory: SessionFactory,
    *,
    forecast_run_id: uuid.UUID,
    station_ids: Sequence[int],
    as_of: datetime.datetime,
    run_kind: RunKind,
    label: str | None,
) -> uuid.UUID:
    """Build and save one plan per station for the day after `as_of`; returns the plan run's id.

    `as_of` is the plan's clock (01:30 in Paris on a live night). Each station's
    facts are its `station_status_15min` row at the quarter-hour mark at or
    before `as_of`. Its riders are the forecast run's middle level for the 14
    planned hours; the 0.25 and 0.75 levels, when the run has them, give the two
    anchors.

    Everything is saved in one transaction, or nothing is. Raises `CannotPlan`
    if the forecast run does not exist, did not end well or was made after
    `as_of`; if no station has a reading at the mark (the 15-minute rows are not
    written yet); or if an open station has no middle forecast for one of its
    planned hours.
    """
    stations = list(dict.fromkeys(station_ids))
    mark = readers.last_quarter_mark(as_of)
    plan_date = plan.plan_date_for(as_of)
    hour_ends = plan.plan_hour_ends(plan_date)
    plan_run_id = uuid.uuid4()
    async with session_factory() as session, session.begin():
        await _check_forecast_run(session, forecast_run_id, as_of)
        facts = await readers.station_facts(session, stations, mark)
        if not facts:
            raise CannotPlan(
                f"no station has a reading at {mark:%Y-%m-%d %H:%M} UTC: "
                "the 15-minute rows of that mark are not written yet"
            )
        forecasts = await _forecasts(session, forecast_run_id, stations, hour_ends)
        plans = []
        curves = []
        for station_id in stations:
            draft = _draft(
                station_id, facts.get(station_id), forecasts.get(station_id, {}), hour_ends
            )
            key = {"plan_run_id": plan_run_id, "station_id": station_id}
            plans.append(
                key
                | {
                    "run_kind": run_kind,
                    "label": label,
                    "as_of": as_of,
                    "plan_date": plan_date,
                    "forecast_run_id": forecast_run_id,
                }
                | _plan_columns(draft)
            )
            curves += [
                key
                | {
                    "start_count": start_count,
                    "turned_away": point.total,
                    "no_bike": point.no_bike,
                    "no_dock": point.no_dock,
                }
                for start_count, point in enumerate(draft.curve or [])
            ]
        await db.upsert(session, Plan, plans)
        await db.upsert(session, PlanCurve, curves)
    return plan_run_id


async def _check_forecast_run(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    forecast_run_id: uuid.UUID,
    as_of: datetime.datetime,
) -> None:
    """Raise `CannotPlan` unless the forecast run ended well, at or before the plan's clock."""
    run = await session.get(ForecastRun, forecast_run_id)
    if run is None:
        raise CannotPlan(f"forecast run {forecast_run_id} does not exist")
    if run.status != ForecastRunStatus.OK:
        raise CannotPlan(f"forecast run {forecast_run_id} has status '{run.status}', not 'ok'")
    if run.as_of > as_of:
        raise CannotPlan(
            f"forecast run {forecast_run_id} was made at {run.as_of:%Y-%m-%d %H:%M} UTC, "
            f"after the plan's clock {as_of:%Y-%m-%d %H:%M} UTC"
        )


async def _forecasts(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    forecast_run_id: uuid.UUID,
    station_ids: Sequence[int],
    hour_ends: Sequence[datetime.datetime],
) -> dict[int, dict[tuple[decimal.Decimal, str], dict[datetime.datetime, float]]]:
    """The run's pickups and returns for the planned hours: station -> (level, target) -> hour."""
    found = await session.execute(
        sqlalchemy.select(
            Forecast.station_id, Forecast.level, Forecast.target, Forecast.target_ts, Forecast.value
        ).where(
            Forecast.forecast_run_id == forecast_run_id,
            Forecast.station_id.in_(station_ids),
            Forecast.target.in_([Target.PICKUPS, Target.RETURNS]),
            Forecast.target_ts.in_(hour_ends),
            Forecast.level.in_([LOW, MIDDLE, HIGH]),
        )
    )
    forecasts: dict[int, dict[tuple[decimal.Decimal, str], dict[datetime.datetime, float]]] = {}
    for station_id, level, target, target_ts, value in found:
        forecasts.setdefault(station_id, {}).setdefault((level, target), {})[target_ts] = value
    return forecasts


def _draft(
    station_id: int,
    facts: plan.StationFacts | None,
    forecast: _Forecast,
    hour_ends: Sequence[datetime.datetime],
) -> plan.Draft:
    """One station's draft. Raises `CannotPlan` for an open station with a forecast hour missing."""

    def riders(
        pickups_level: decimal.Decimal, returns_level: decimal.Decimal
    ) -> plan.Riders | None:
        """The day at the two given levels, or None unless the run has every planned hour."""
        pickups = forecast.get((pickups_level, Target.PICKUPS), {})
        returns = forecast.get((returns_level, Target.RETURNS), {})
        if any(hour_end not in pickups or hour_end not in returns for hour_end in hour_ends):
            return None
        return plan.Riders(
            pickups=tuple(pickups[hour_end] for hour_end in hour_ends),
            returns=tuple(returns[hour_end] for hour_end in hour_ends),
        )

    middle = riders(MIDDLE, MIDDLE)
    if middle is None and plan.station_state(facts) is StationState.OPEN:
        pickups = forecast.get((MIDDLE, Target.PICKUPS), {})
        returns = forecast.get((MIDDLE, Target.RETURNS), {})
        covered = sum(hour_end in pickups and hour_end in returns for hour_end in hour_ends)
        raise CannotPlan(
            f"station {station_id} has a middle forecast of pickups and returns for only "
            f"{covered} of its {len(hour_ends)} planned hours"
        )
    return plan.draft_plan(facts, middle, drain_more=riders(HIGH, LOW), fill_more=riders(LOW, HIGH))


def _plan_columns(draft: plan.Draft) -> dict[str, object]:
    """The `agent.plans` columns a draft fills, review columns included."""
    no_review = draft.station_state is not StationState.OPEN
    return {
        "docks": draft.docks,
        "count_at_0130": draft.count,
        "station_state": draft.station_state,
        "target": draft.target,
        "good_low": draft.good_low,
        "good_high": draft.good_high,
        "turned_away_at_count": draft.turned_away_at_count,
        "turned_away_at_target": draft.turned_away_at_target,
        "anchor_drain_more": draft.anchor_drain_more,
        "anchor_fill_more": draft.anchor_fill_more,
        "draft_move": draft.draft_move,
        "draft_rule": draft.draft_rule,
        "review": Review.NOT_NEEDED if no_review else Review.PENDING,
        "final_move": 0 if no_review else None,
        "reason": _NO_REVIEW_REASONS.get(draft.draft_rule),
        "agent_run_id": None,
        "published_at": None,
    }
