"""Reads one station's facts for the brief, as the database stood at the plan's clock.

Every query stops at the plan's `as_of`: a row stamped after it is never read.
The track record reads `plan_scores` and `forecast_scores` as they are; it never
works a score out again.
"""

import collections
import datetime
import decimal
from collections.abc import Iterable, Sequence
from typing import Any, Final, Literal, cast

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio
import sqlalchemy.orm

from velib.agent import tables
from velib.agent.review.plan_review import brief
from velib.models import (
    TIMESTAMPTZ,
    CalendarDay,
    Station,
    StationFacts,
    StationNeighbour,
    StationStatus,
    WeatherForecast,
)

HOUR: Final = datetime.timedelta(hours=1)
# An hourly weather value is built from four 15-minute steps; with fewer, a total is short.
STEPS_IN_AN_HOUR: Final = 4
# The track record: how many same weekdays, and how many days of forecast scores.
SAME_WEEKDAYS: Final = 4
MISS_DAYS: Final = 7
# A draft was "fine" on a past closure night if it turned away at most this many
# riders more than the best plan for the real day. The same one rider the plan
# uses for its good range, and the test nights use to pass a "keep".
FINE_WITHIN_RIDERS: Final = 1.0

LOW: Final = decimal.Decimal("0.10")
HIGH: Final = decimal.Decimal("0.90")

# The views this module reads. Views have no model class, so each is declared
# here with only the columns used.
_MODEL_HOURS: Final = sqlalchemy.table(
    "station_hourly_model",
    sqlalchemy.column("station_id", sqlalchemy.BigInteger),
    sqlalchemy.column("ts", TIMESTAMPTZ),
    sqlalchemy.column("pickups_model", sqlalchemy.Float),
    sqlalchemy.column("returns_model", sqlalchemy.Float),
)
_WEATHER_POINTS: Final = sqlalchemy.table(
    "station_weather_point",
    sqlalchemy.column("station_id", sqlalchemy.BigInteger),
    sqlalchemy.column("point", sqlalchemy.SmallInteger),
)

type Connection = sqlalchemy.ext.asyncio.AsyncConnection
type ClosureLabel = Literal["fine", "fewer", "more"]


class FactsMissing(Exception):
    """A fact the brief can't do without is not in the database; `str()` says which."""


def planned_hours(day: datetime.date) -> tuple[datetime.datetime, datetime.datetime]:
    """The planned hours of `day` as bounds on an hour's END: after the first, up to the second."""
    first = datetime.datetime.combine(day, datetime.time(brief.FIRST_HOUR), brief.PARIS)
    last = datetime.datetime.combine(day, datetime.time(brief.LAST_HOUR), brief.PARIS)
    return first.astimezone(datetime.UTC), last.astimezone(datetime.UTC)


def _paris_hour(hour_end: datetime.datetime) -> int:
    """The Paris clock hour in which the hour that ends at `hour_end` starts."""
    return (hour_end - HOUR).astimezone(brief.PARIS).hour


def _is_open() -> sqlalchemy.ColumnElement[bool]:
    """A status row of a station that takes riders: the feed's three flags are all on."""
    return sqlalchemy.and_(
        StationStatus.is_installed, StationStatus.is_renting, StationStatus.is_returning
    )


def closure_label(
    *, draft_start: int, draft_turned_away: float, best_start: int, best_turned_away: float
) -> ClosureLabel:
    """What a past closure night says about one station's draft.

    "fine" if the draft turned away at most `FINE_WITHIN_RIDERS` more riders than
    the best plan for the real day. Otherwise the station needed "more" bikes if
    the best start count was above the draft's, and "fewer" if below.
    """
    if draft_turned_away - best_turned_away <= FINE_WITHIN_RIDERS or best_start == draft_start:
        return "fine"
    return "more" if best_start > draft_start else "fewer"


def closure_record(
    nights: Iterable[tuple[datetime.date, ClosureLabel]],
) -> brief.ClosureRecord | None:
    """The labels of past closure nights added up; None if there are none."""
    listed = list(nights)
    if not listed:
        return None
    counts = collections.Counter(label for _, label in listed)
    return brief.ClosureRecord(
        nights=len({day for day, _ in listed}),
        stations=len(listed),
        fine=counts["fine"],
        fewer=counts["fewer"],
        more=counts["more"],
    )


def _same_runs(plan: tables.Plan) -> sqlalchemy.ColumnElement[bool]:
    """Earlier plans of the same kind of run: a replay only ever sees its own set."""
    return sqlalchemy.and_(
        tables.Plan.run_kind == plan.run_kind,
        tables.Plan.label.is_not_distinct_from(plan.label),
        tables.Plan.plan_date < plan.plan_date,
        tables.Plan.as_of < plan.as_of,
    )


async def _clock(connection: Connection, plan: tables.Plan) -> brief.ClockFacts:
    """The run time and what kind of day is planned."""
    day = (
        await connection.execute(
            sqlalchemy.select(
                CalendarDay.day_type, CalendarDay.is_public_holiday, CalendarDay.is_school_holiday
            ).where(CalendarDay.day == plan.plan_date)
        )
    ).one_or_none()
    if day is None:
        raise FactsMissing(f"the calendar has no row for {plan.plan_date.isoformat()}")
    return brief.ClockFacts(
        run_time=plan.as_of,
        plan_date=plan.plan_date,
        day_type=day.day_type,
        is_public_holiday=day.is_public_holiday,
        is_school_holiday=day.is_school_holiday,
    )


async def _station(connection: Connection, plan: tables.Plan) -> brief.StationFacts:
    """The station's name and place, with the docks and the count the plan used."""
    if plan.docks is None or plan.count_at_0130 is None:
        raise FactsMissing("the plan has no dock count or bike count for this station")
    station = (
        await connection.execute(
            sqlalchemy.select(
                Station.name, Station.latitude, Station.longitude, StationFacts.area_name
            )
            .outerjoin(StationFacts, StationFacts.station_id == Station.station_id)
            .where(Station.station_id == plan.station_id)
        )
    ).one_or_none()
    if station is None:
        raise FactsMissing(f"station {plan.station_id} is not in the stations table")
    return brief.StationFacts(
        station_id=plan.station_id,
        name=station.name,
        area_name=station.area_name,
        latitude=station.latitude,
        longitude=station.longitude,
        docks=plan.docks,
        count_at_0130=plan.count_at_0130,
    )


async def _shut_since(
    connection: Connection, station_id: int, as_of: datetime.datetime
) -> datetime.datetime | None:
    """The first check of the shut spell a station is in at `as_of`; None if it was never open."""
    known = sqlalchemy.and_(StationStatus.station_id == station_id, StationStatus.ts <= as_of)
    last_open = await connection.scalar(
        sqlalchemy.select(sqlalchemy.func.max(StationStatus.ts)).where(known, _is_open())
    )
    if last_open is None:
        return None
    return await connection.scalar(
        sqlalchemy.select(sqlalchemy.func.min(StationStatus.ts)).where(
            known, StationStatus.ts > last_open
        )
    )


async def _neighbours(
    connection: Connection, plan: tables.Plan
) -> tuple[list[brief.Neighbour], list[brief.ShutStation]]:
    """The stations within 300 m, and those within 600 m that are shut at the run time.

    A station's state is its newest 15-minute check at or before the run time. A
    station with no check in the day before the run is not called shut: nothing
    is known about it.
    """
    near = sqlalchemy.and_(
        StationNeighbour.station_id == plan.station_id,
        StationNeighbour.distance_m <= brief.SHUT_METRES,
    )
    newest = (
        sqlalchemy.select(StationStatus.station_id, _is_open().label("is_open"))
        .where(
            StationStatus.ts <= plan.as_of,
            StationStatus.ts > plan.as_of - datetime.timedelta(days=1),
            StationStatus.station_id.in_(
                sqlalchemy.select(StationNeighbour.neighbour_id).where(near)
            ),
        )
        .ext(sqlalchemy.dialects.postgresql.distinct_on(StationStatus.station_id))
        .order_by(StationStatus.station_id, StationStatus.ts.desc())
        .subquery()
    )
    rows = (
        await connection.execute(
            sqlalchemy.select(
                StationNeighbour.neighbour_id,
                Station.name,
                StationNeighbour.distance_m,
                newest.c.is_open,
            )
            .join(Station, Station.station_id == StationNeighbour.neighbour_id)
            .outerjoin(newest, newest.c.station_id == StationNeighbour.neighbour_id)
            .where(near)
            .order_by(StationNeighbour.distance_m, StationNeighbour.neighbour_id)
        )
    ).all()
    neighbours = [
        brief.Neighbour(
            station_id=row.neighbour_id,
            name=row.name,
            distance_m=row.distance_m,
            is_shut=row.is_open is False,
        )
        for row in rows
        if row.distance_m <= brief.NEIGHBOUR_METRES
    ]
    shut = [
        brief.ShutStation(
            station_id=row.neighbour_id,
            name=row.name,
            distance_m=row.distance_m,
            shut_since=await _shut_since(connection, row.neighbour_id, plan.as_of),
        )
        for row in rows
        if row.is_open is False
    ]
    return neighbours, shut


def _mean(values: Sequence[float | None]) -> float | None:
    """The mean of `values`; None if any is missing."""
    known = [value for value in values if value is not None]
    return sum(known) / len(known) if known and len(known) == len(values) else None


def _total(values: Sequence[float | None]) -> float | None:
    """The sum of `values`; None if any is missing."""
    known = [value for value in values if value is not None]
    return sum(known) if known and len(known) == len(values) else None


async def _weather(connection: Connection, plan: tables.Plan) -> brief.WeatherFacts:
    """The newest weather forecast fetched at or before the run time, per planned hour.

    An hour is built from its four 15-minute steps, as the hourly weather view
    builds it: the mean temperature and wind, the total precipitation, and the
    worst (highest) weather code. An hour with fewer than four steps is left out.
    """
    point = await connection.scalar(
        sqlalchemy.select(_WEATHER_POINTS.c.point).where(
            _WEATHER_POINTS.c.station_id == plan.station_id
        )
    )
    if point is None:
        return brief.WeatherFacts(point=None, fetched_at=None, hours=[])
    fetched_at = await connection.scalar(
        sqlalchemy.select(sqlalchemy.func.max(WeatherForecast.fetched_at)).where(
            WeatherForecast.point == point, WeatherForecast.fetched_at <= plan.as_of
        )
    )
    if fetched_at is None:
        return brief.WeatherFacts(point=point, fetched_at=None, hours=[])
    first, last = planned_hours(plan.plan_date)
    steps = (
        await connection.execute(
            sqlalchemy.select(
                WeatherForecast.target_time,
                WeatherForecast.weather_code,
                WeatherForecast.precipitation_mm,
                WeatherForecast.temperature_c,
                WeatherForecast.wind_speed_kmh,
            )
            .where(
                WeatherForecast.point == point,
                WeatherForecast.fetched_at == fetched_at,
                WeatherForecast.target_time > first,
                WeatherForecast.target_time <= last,
            )
            .order_by(WeatherForecast.target_time)
        )
    ).all()
    by_hour: dict[datetime.datetime, list[Any]] = collections.defaultdict(list)
    for step in steps:
        # A step at 06:15, 06:30, 06:45 or 07:00 belongs to the hour that ends at 07:00.
        seconds = (step.target_time - first).total_seconds()
        by_hour[first + HOUR * -(-seconds // HOUR.total_seconds())].append(step)
    hours = []
    for hour_end, of_hour in sorted(by_hour.items()):
        if len(of_hour) != STEPS_IN_AN_HOUR:
            continue
        codes = [step.weather_code for step in of_hour if step.weather_code is not None]
        hours.append(
            brief.WeatherHour(
                paris_hour=_paris_hour(hour_end),
                weather_code=max(codes, default=None),
                rain_mm=_total([step.precipitation_mm for step in of_hour]),
                temperature_c=_mean([step.temperature_c for step in of_hour]),
                wind_kmh=_mean([step.wind_speed_kmh for step in of_hour]),
            )
        )
    return brief.WeatherFacts(point=point, fetched_at=fetched_at, hours=hours)


async def _forecast(connection: Connection, plan: tables.Plan) -> list[brief.ForecastHour]:
    """The plan's own forecast run: pick-ups and returns per planned hour at three levels."""
    first, last = planned_hours(plan.plan_date)
    rows = (
        await connection.execute(
            sqlalchemy.select(
                tables.Forecast.target_ts,
                tables.Forecast.target,
                tables.Forecast.level,
                tables.Forecast.value,
            ).where(
                tables.Forecast.forecast_run_id == plan.forecast_run_id,
                tables.Forecast.station_id == plan.station_id,
                tables.Forecast.target.in_([tables.Target.PICKUPS, tables.Target.RETURNS]),
                tables.Forecast.level.in_([LOW, tables.MIDDLE, HIGH]),
                tables.Forecast.target_ts > first,
                tables.Forecast.target_ts <= last,
            )
        )
    ).all()
    values = {(row.target_ts, row.target, row.level): row.value for row in rows}

    def levels(hour_end: datetime.datetime, target: tables.Target) -> brief.Levels:
        return brief.Levels(
            low=values.get((hour_end, target, LOW)),
            middle=values.get((hour_end, target, tables.MIDDLE)),
            high=values.get((hour_end, target, HIGH)),
        )

    return [
        brief.ForecastHour(
            paris_hour=_paris_hour(hour_end),
            pickups=levels(hour_end, tables.Target.PICKUPS),
            returns=levels(hour_end, tables.Target.RETURNS),
        )
        for hour_end in sorted({row.target_ts for row in rows})
    ]


def _draft(plan: tables.Plan) -> brief.DraftFacts:
    """The draft columns of the plan row."""
    return brief.DraftFacts(
        target=plan.target,
        good_low=plan.good_low,
        good_high=plan.good_high,
        draft_move=plan.draft_move,
        draft_rule=plan.draft_rule,
        turned_away_at_count=plan.turned_away_at_count,
        turned_away_at_target=plan.turned_away_at_target,
        anchor_drain_more=plan.anchor_drain_more,
        anchor_fill_more=plan.anchor_fill_more,
    )


async def _forecast_for_day(
    connection: Connection, plan: tables.Plan, day: datetime.date
) -> dict[str, float]:
    """What the plan of an earlier `day` forecast here, added over the hours that were seen."""
    first, last = planned_hours(day)
    rows = (
        await connection.execute(
            sqlalchemy.select(
                tables.ForecastScore.target, sqlalchemy.func.sum(tables.ForecastScore.middle)
            )
            .join(
                tables.Plan,
                sqlalchemy.and_(
                    tables.Plan.forecast_run_id == tables.ForecastScore.forecast_run_id,
                    tables.Plan.station_id == tables.ForecastScore.station_id,
                ),
            )
            .where(
                _same_runs(plan),
                tables.Plan.station_id == plan.station_id,
                tables.Plan.plan_date == day,
                tables.ForecastScore.target_ts > first,
                tables.ForecastScore.target_ts <= last,
                tables.ForecastScore.actual.is_not(None),
            )
            .group_by(tables.ForecastScore.target)
        )
    ).all()
    return {target: float(total) for target, total in rows}


async def _same_weekdays(connection: Connection, plan: tables.Plan) -> list[brief.PastDay]:
    """The last few days of the planned day's weekday that the hourly data holds."""
    days = []
    for weeks in range(1, SAME_WEEKDAYS + 1):
        day = plan.plan_date - datetime.timedelta(weeks=weeks)
        first, last = planned_hours(day)
        seen = (
            await connection.execute(
                sqlalchemy.select(
                    sqlalchemy.func.count(),
                    sqlalchemy.func.sum(_MODEL_HOURS.c.pickups_model),
                    sqlalchemy.func.sum(_MODEL_HOURS.c.returns_model),
                    sqlalchemy.func.count().filter(
                        _MODEL_HOURS.c.pickups_model.is_not(None),
                        _MODEL_HOURS.c.returns_model.is_not(None),
                    ),
                ).where(
                    _MODEL_HOURS.c.station_id == plan.station_id,
                    _MODEL_HOURS.c.ts > first,
                    _MODEL_HOURS.c.ts <= last,
                    _MODEL_HOURS.c.ts <= plan.as_of,
                )
            )
        ).one()
        rows, pickups, returns, both_seen = seen
        if not rows:
            continue
        forecast = await _forecast_for_day(connection, plan, day)
        days.append(
            brief.PastDay(
                day=day,
                pickups=pickups,
                returns=returns,
                hidden_hours=(brief.LAST_HOUR - brief.FIRST_HOUR) - both_seen,
                forecast_pickups=forecast.get(tables.Target.PICKUPS),
                forecast_returns=forecast.get(tables.Target.RETURNS),
            )
        )
    return days


async def _misses(connection: Connection, plan: tables.Plan) -> list[brief.ForecastMiss]:
    """How the forecasts of this kind of run did here over the days before the run.

    Only the source of the plan's own forecast run counts, so a baseline's scores
    are never mixed in.
    """
    this_run = tables.ForecastRun.forecast_run_id == plan.forecast_run_id
    source = sqlalchemy.select(tables.ForecastRun.source).where(this_run).scalar_subquery()
    rows = (
        await connection.execute(
            sqlalchemy.select(
                tables.ForecastScore.target,
                sqlalchemy.func.count(),
                sqlalchemy.func.avg(tables.ForecastScore.actual),
                sqlalchemy.func.avg(tables.ForecastScore.middle),
                sqlalchemy.func.avg(sqlalchemy.func.abs(tables.ForecastScore.error)),
            )
            .join(
                tables.ForecastRun,
                tables.ForecastRun.forecast_run_id == tables.ForecastScore.forecast_run_id,
            )
            .where(
                tables.ForecastScore.station_id == plan.station_id,
                tables.ForecastScore.target.in_([tables.Target.PICKUPS, tables.Target.RETURNS]),
                tables.ForecastScore.source == source,
                tables.ForecastScore.run_kind == plan.run_kind,
                tables.ForecastRun.label.is_not_distinct_from(plan.label),
                tables.ForecastScore.as_of < plan.as_of,
                tables.ForecastScore.target_ts > plan.as_of - datetime.timedelta(days=MISS_DAYS),
                tables.ForecastScore.target_ts <= plan.as_of,
                tables.ForecastScore.actual.is_not(None),
            )
            .group_by(tables.ForecastScore.target)
            .order_by(tables.ForecastScore.target)
        )
    ).all()
    return [
        brief.ForecastMiss(
            target=cast("Literal['pickups', 'returns']", target),
            hours=hours,
            mean_actual=mean_actual,
            mean_forecast=mean_forecast,
            mean_abs_miss=mean_abs_miss,
        )
        for target, hours, mean_actual, mean_forecast, mean_abs_miss in rows
    ]


def _scored() -> sqlalchemy.ColumnElement[bool]:
    """The join of a plan row to its `plan_scores` rows."""
    return sqlalchemy.and_(
        tables.PlanScore.plan_run_id == tables.Plan.plan_run_id,
        tables.PlanScore.station_id == tables.Plan.station_id,
    )


async def _last_plan(connection: Connection, plan: tables.Plan) -> brief.LastPlan | None:
    """The newest earlier plan of this station that has scores."""
    last = (
        await connection.execute(
            sqlalchemy.select(
                tables.Plan.plan_run_id,
                tables.Plan.plan_date,
                tables.Plan.review,
                tables.Plan.final_move,
            )
            .where(
                _same_runs(plan),
                tables.Plan.station_id == plan.station_id,
                sqlalchemy.exists().where(_scored()),
            )
            .order_by(tables.Plan.plan_date.desc(), tables.Plan.as_of.desc())
            .limit(1)
        )
    ).one_or_none()
    if last is None:
        return None
    scores = (
        await connection.execute(
            sqlalchemy.select(
                tables.PlanScore.which, tables.PlanScore.start_count, tables.PlanScore.turned_away
            ).where(
                tables.PlanScore.plan_run_id == last.plan_run_id,
                tables.PlanScore.station_id == plan.station_id,
            )
        )
    ).all()
    return brief.LastPlan(
        plan_date=last.plan_date,
        review=last.review,
        final_move=last.final_move,
        scores=[
            brief.PlanScoreLine(which=which, start_count=start_count, turned_away=turned_away)
            for which, start_count, turned_away in scores
        ],
    )


async def _closures(connection: Connection, plan: tables.Plan) -> brief.ClosureRecord | None:
    """What earlier nights with a shut station nearby did to the drafts of planned stations.

    A night counts for a station if the station itself was open and one or more
    stations within 300 m were shut at that night's own run time.
    """
    draft = sqlalchemy.orm.aliased(tables.PlanScore)
    best = sqlalchemy.orm.aliased(tables.PlanScore)
    newest_check = (
        sqlalchemy.select(_is_open().label("is_open"))
        .where(
            StationStatus.station_id == StationNeighbour.neighbour_id,
            StationStatus.ts <= tables.Plan.as_of,
            StationStatus.ts > tables.Plan.as_of - datetime.timedelta(days=1),
        )
        .order_by(StationStatus.ts.desc())
        .limit(1)
        .correlate(StationNeighbour, tables.Plan)
        .scalar_subquery()
    )
    shut_nearby = (
        sqlalchemy.exists()
        .where(
            StationNeighbour.station_id == tables.Plan.station_id,
            StationNeighbour.distance_m <= brief.NEIGHBOUR_METRES,
            newest_check.is_(False),
        )
        .correlate(tables.Plan)
    )
    rows = (
        await connection.execute(
            sqlalchemy.select(
                tables.Plan.plan_date,
                draft.start_count,
                draft.turned_away,
                best.start_count,
                best.turned_away,
            )
            .join(
                draft,
                sqlalchemy.and_(
                    draft.plan_run_id == tables.Plan.plan_run_id,
                    draft.station_id == tables.Plan.station_id,
                    draft.which == tables.Which.DRAFT,
                ),
            )
            .join(
                best,
                sqlalchemy.and_(
                    best.plan_run_id == tables.Plan.plan_run_id,
                    best.station_id == tables.Plan.station_id,
                    best.which == tables.Which.PERFECT,
                ),
            )
            .where(
                _same_runs(plan),
                tables.Plan.station_state == tables.StationState.OPEN,
                shut_nearby,
            )
        )
    ).all()
    return closure_record(
        (
            day,
            closure_label(
                draft_start=draft_start,
                draft_turned_away=draft_turned_away,
                best_start=best_start,
                best_turned_away=best_turned_away,
            ),
        )
        for day, draft_start, draft_turned_away, best_start, best_turned_away in rows
    )


async def load_facts(connection: Connection, plan: tables.Plan) -> brief.BriefFacts:
    """Everything the brief says about the station of `plan`, as of the plan's clock.

    Raises `FactsMissing` if the station, its counts or the calendar day are not there.
    """
    neighbours, shut_nearby = await _neighbours(connection, plan)
    return brief.BriefFacts(
        clock=await _clock(connection, plan),
        station=await _station(connection, plan),
        neighbours=neighbours,
        shut_nearby=shut_nearby,
        weather=await _weather(connection, plan),
        forecast=await _forecast(connection, plan),
        draft=_draft(plan),
        same_weekdays=await _same_weekdays(connection, plan),
        misses=await _misses(connection, plan),
        last_plan=await _last_plan(connection, plan),
        closures=await _closures(connection, plan),
    )
