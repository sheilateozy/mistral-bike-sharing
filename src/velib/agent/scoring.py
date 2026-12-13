"""Scoring: once a day has happened, how many riders each plan would have turned away.

A plan is scored by replaying the real day's riders through the station from a
starting count, with the same code that built the plan. Four starting counts are
replayed: the one the station really had at 06:00, the draft's, the reviewed
plan's, and the one the plan code picks when it is given the real day itself (a
perfect forecast).

The real day's riders are not fully seen. While a station is empty it records no
pickups, whoever wanted one. So the riders of those minutes are filled in from
what is usual for that station, hour and kind of day. `Fill` names the two ways
to say "usual".

Forecasts are scored too, hour by hour, against the model-ready counts.
"""

import enum
import uuid
from collections.abc import Sequence

import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib import db
from velib.agent import plan, readers
from velib.agent.tables import (
    MIDDLE,
    Forecast,
    ForecastScore,
    Plan,
    PlanScore,
    StationState,
    Target,
    Which,
)
from velib.models import StationHour

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

log = structlog.get_logger()


class Fill(enum.StrEnum):
    """How the riders of a hidden minute are estimated.

    `PER_MINUTE_SERVED` is the rule of the design page: all riders seen, divided
    by all the minutes the station could serve them. `SEEN_HOURS` is the rule the
    baseline forecast uses: the mean of the hours seen for at least 45 minutes.
    """

    PER_MINUTE_SERVED = "per_minute_served"
    SEEN_HOURS = "seen_hours"


def real_riders(
    hours: Sequence[StationHour], usual: Sequence[readers.UsualHour | None]
) -> plan.Riders:
    """The riders a station really had in each hour: those seen, plus those it could not serve.

    Per hour: the pickups counted, plus the usual pickups per minute times the
    minutes the station sat empty. The same for returns and the minutes it sat
    full. A side with no usual rate adds nothing.
    """
    pickups = []
    returns = []
    for hour, rate in zip(hours, usual, strict=True):
        usual_pickups = (rate.pickups if rate else None) or 0.0
        usual_returns = (rate.returns if rate else None) or 0.0
        pickups.append((hour.pickups or 0) + usual_pickups / 60 * hour.readings_empty)
        returns.append((hour.returns or 0) + usual_returns / 60 * hour.readings_full)
    return plan.Riders(pickups=tuple(pickups), returns=tuple(returns))


async def score_plans(
    session_factory: SessionFactory,
    *,
    plan_run_id: uuid.UUID,
    fill: Fill = Fill.PER_MINUTE_SERVED,
) -> int:
    """Replay the real day for each plan of a night and save the scores; returns stations scored.

    A station is scored only if it was open when planned, all 14 of its real
    hours are in `station_hourly` with whole flows and no out-of-service mark,
    and it had a fresh count at 06:00. Otherwise it gets no row at all, so every
    scored station has the same starting counts to compare. A `final` row is
    written once the plan has a final move.

    "Usual", for the hidden minutes, uses only hours stamped at or before the
    plan's own clock, so a score never changes when it is worked out again
    later. Saving is an upsert: scoring again after the review adds `final`.
    """
    async with session_factory() as session, session.begin():
        plans = list(
            await session.scalars(
                sqlalchemy.select(Plan).where(
                    Plan.plan_run_id == plan_run_id, Plan.station_state == StationState.OPEN
                )
            )
        )
        if not plans:
            return 0
        station_ids = [saved.station_id for saved in plans]
        as_of, plan_date = plans[0].as_of, plans[0].plan_date
        hour_ends = plan.plan_hour_ends(plan_date)
        calendar = await readers.calendar_hours(session, hour_ends)
        usual_reader = (
            readers.served_rates if fill is Fill.PER_MINUTE_SERVED else readers.usual_hours
        )
        usual = await usual_reader(session, station_ids, as_of)
        real = await readers.real_hours(session, station_ids, hour_ends)
        at_six = await readers.station_facts(session, station_ids, hour_ends[0] - readers.HOUR)

        rows = []
        scored = 0
        for saved in plans:
            hours = [real.get((saved.station_id, hour_end)) for hour_end in hour_ends]
            six = at_six.get(saved.station_id)
            whole = [hour for hour in hours if hour is not None and _whole(hour)]
            if len(whole) < len(hour_ends) or six is None or six.bikes is None:
                continue
            riders = real_riders(
                whole,
                [
                    usual.get(
                        (
                            saved.station_id,
                            calendar[hour_end].paris_hour,
                            calendar[hour_end].working_day,
                        )
                    )
                    for hour_end in hour_ends
                ],
            )
            rows += _score_rows(saved, six.bikes, riders)
            scored += 1
        await db.upsert(session, PlanScore, rows)
    log.info(
        "plan_scores_written",
        plan_run_id=str(plan_run_id),
        fill=fill,
        stations_scored=scored,
        stations_not_scored=len(plans) - scored,
    )
    return scored


def _whole(hour: StationHour) -> bool:
    """Whether an hour's riders can be trusted: all its flows counted, never out of service."""
    return hour.flow_marks == readers.FLOW_MARKS_IN_AN_HOUR and hour.marks_out_of_service == 0


def _score_rows(saved: Plan, bikes_at_six: int, riders: plan.Riders) -> list[dict[str, object]]:
    """One open station's `plan_scores` rows: the real day played from each starting count."""
    # An open plan always has its docks and count; the columns are nullable for the others.
    docks = saved.docks or 0
    count = saved.count_at_0130 or 0
    curve = plan.turned_away_curve(docks, riders)
    perfect = plan.draft_plan(
        plan.StationFacts(
            bikes=count,
            free_docks=docks - count,
            is_installed=True,
            is_renting=True,
            is_returning=True,
            is_dead=False,
        ),
        riders,
    )
    starts = {
        Which.AS_IT_WAS: bikes_at_six,
        Which.DRAFT: count + saved.draft_move,
        Which.PERFECT: count + perfect.draft_move,
    }
    if saved.final_move is not None:
        starts[Which.FINAL] = count + saved.final_move
    rows: list[dict[str, object]] = []
    for which, start in starts.items():
        # A station can't start below 0 or above its docks, whatever a count or a move says.
        start_count = min(max(start, 0), docks)
        rows.append(
            {
                "plan_run_id": saved.plan_run_id,
                "station_id": saved.station_id,
                "plan_date": saved.plan_date,
                "which": which,
                "start_count": start_count,
                "turned_away": curve[start_count].total,
                "no_bike": curve[start_count].no_bike,
                "no_dock": curve[start_count].no_dock,
            }
        )
    return rows


async def score_forecasts(session_factory: SessionFactory, *, forecast_run_id: uuid.UUID) -> int:
    """Score a forecast run's middle level against each hour that has happened; returns rows saved.

    An hour has happened when it has a row in `station_hourly_model`. The actual
    is the model-ready count for pickups and returns, and the bike count at the
    end of the hour for bikes available. When the actual is NULL (a hidden hour,
    or no fresh count) the row is still saved, with no error, so the share of
    hours that could be scored stays visible. Saving is an upsert.
    """
    hours = readers.MODEL_HOURS.c
    async with session_factory() as session, session.begin():
        found = await session.execute(
            sqlalchemy.select(Forecast, hours.pickups_model, hours.returns_model, hours.bikes)
            .join(
                readers.MODEL_HOURS,
                sqlalchemy.and_(
                    hours.station_id == Forecast.station_id, hours.ts == Forecast.target_ts
                ),
            )
            .where(Forecast.forecast_run_id == forecast_run_id, Forecast.level == MIDDLE)
        )
        rows = []
        for forecast, pickups, returns, bikes in found:
            actual = {
                Target.PICKUPS: pickups,
                Target.RETURNS: returns,
                Target.BIKES_AVAILABLE: bikes,
            }[Target(forecast.target)]
            rows.append(
                {
                    "forecast_run_id": forecast.forecast_run_id,
                    "source": forecast.source,
                    "as_of": forecast.as_of,
                    "run_kind": forecast.run_kind,
                    "station_id": forecast.station_id,
                    "target": forecast.target,
                    "target_ts": forecast.target_ts,
                    "hours_ahead": forecast.hours_ahead,
                    "actual": actual,
                    "middle": forecast.value,
                    "error": None if actual is None else forecast.value - actual,
                }
            )
        await db.upsert(session, ForecastScore, rows)
    log.info("forecast_scores_written", forecast_run_id=str(forecast_run_id), rows=len(rows))
    return len(rows)
