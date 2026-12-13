"""The rules-based night: the baseline forecast, the plans built on it, and their scores.

This is the agent with no model in it: rung 2 of the ladder, the plan every
other plan has to beat. The same plan code and the same scorer run on Timestral's
forecast; only the forecast run differs.

As a command, for one live night, for scoring it the day after, and for
replaying past nights (each as of its own 01:30, so nothing later leaks in):

    python -m velib.agent.rules_night plan --stations 213688169,4294967301
    python -m velib.agent.rules_night score --plan-run <plan run id>
    python -m velib.agent.rules_night replay --stations ... --first 2026-11-20 --days 22

`replay` logs one line per day and a summary: riders turned away a day from each
starting count, the bikes the draft moves and the stations it visits.
"""

import argparse
import asyncio
import dataclasses
import datetime
import statistics
import uuid
from collections.abc import Callable, Sequence

import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib import config, db, logs
from velib.agent import baseline, plan, plan_writer, scoring
from velib.agent.tables import Plan, PlanScore, RunKind, Which

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Clock = Callable[[], datetime.datetime]

log = structlog.get_logger()

# The nightly plan is made at 01:30 in Paris, for the Paris day that has just begun.
PLAN_TIME = datetime.time(1, 30)


@dataclasses.dataclass(frozen=True)
class DayLadder:
    """One scored day, all scored stations together.

    `turned_away` is riders turned away by starting count (`as_it_was`, `draft`,
    `perfect`, and `final` once reviewed). `bikes_moved` and `stops` are what the
    draft costs: bikes on or off the truck, and stations it visits.
    """

    plan_date: datetime.date
    stations: int
    turned_away: dict[str, float]
    bikes_moved: int
    stops: int


def plan_clock(plan_date: datetime.date) -> datetime.datetime:
    """The moment the plan for the Paris day `plan_date` is made, in UTC."""
    return datetime.datetime.combine(plan_date, PLAN_TIME, tzinfo=plan.PARIS).astimezone(
        datetime.UTC
    )


async def plan_night(
    session_factory: SessionFactory,
    *,
    station_ids: Sequence[int],
    as_of: datetime.datetime,
    run_kind: RunKind,
    label: str | None,
    clock: Clock,
) -> uuid.UUID:
    """Forecast by the rules and plan on that forecast, as of `as_of`; returns the plan run's id.

    Raises `plan_writer.CannotPlan` when the plans cannot be built; the forecast
    run stays saved.
    """
    forecast_run_id = await baseline.write_baseline_forecast(
        session_factory,
        station_ids=station_ids,
        as_of=as_of,
        run_kind=run_kind,
        label=label,
        clock=clock,
    )
    return await plan_writer.write_plans(
        session_factory,
        forecast_run_id=forecast_run_id,
        station_ids=station_ids,
        as_of=as_of,
        run_kind=run_kind,
        label=label,
    )


async def score_night(
    session_factory: SessionFactory, *, plan_run_id: uuid.UUID, fill: scoring.Fill
) -> int:
    """Score a night's plans, and the forecast run they were built on; returns stations scored."""
    async with session_factory() as session:
        forecast_run_id = await session.scalar(
            sqlalchemy.select(Plan.forecast_run_id).where(Plan.plan_run_id == plan_run_id).limit(1)
        )
    if forecast_run_id is not None:
        await scoring.score_forecasts(session_factory, forecast_run_id=forecast_run_id)
    return await scoring.score_plans(session_factory, plan_run_id=plan_run_id, fill=fill)


async def ladder(session_factory: SessionFactory, plan_run_id: uuid.UUID) -> DayLadder | None:
    """A scored night's totals over its scored stations, or None when no station was scored."""
    scored_plan = sqlalchemy.and_(
        Plan.plan_run_id == PlanScore.plan_run_id, Plan.station_id == PlanScore.station_id
    )
    async with session_factory() as session:
        totals = (
            await session.execute(
                sqlalchemy.select(
                    PlanScore.which,
                    PlanScore.plan_date,
                    sqlalchemy.func.sum(PlanScore.turned_away),
                    sqlalchemy.func.count(),
                    sqlalchemy.func.sum(sqlalchemy.func.abs(Plan.draft_move)),
                    sqlalchemy.func.count().filter(Plan.draft_move != 0),
                )
                .join(Plan, scored_plan)
                .where(PlanScore.plan_run_id == plan_run_id)
                .group_by(PlanScore.which, PlanScore.plan_date)
            )
        ).all()
    if not totals:
        return None
    # Every scored station has a draft row; a final row exists only once it is reviewed.
    [(_, plan_date, _, stations, bikes_moved, stops)] = [
        total for total in totals if total[0] == Which.DRAFT
    ]
    return DayLadder(
        plan_date=plan_date,
        stations=stations,
        turned_away={which: turned_away for which, _, turned_away, *_ in totals},
        bikes_moved=int(bikes_moved),
        stops=stops,
    )


async def replay(
    session_factory: SessionFactory,
    *,
    station_ids: Sequence[int],
    plan_dates: Sequence[datetime.date],
    label: str,
    fill: scoring.Fill,
    clock: Clock,
) -> list[DayLadder]:
    """Plan and score each past day as of its own 01:30; returns the scored days, oldest first.

    A day whose plans cannot be built, or with no station to score, is logged
    and left out.
    """
    days = []
    for plan_date in sorted(plan_dates):
        try:
            plan_run_id = await plan_night(
                session_factory,
                station_ids=station_ids,
                as_of=plan_clock(plan_date),
                run_kind=RunKind.REPLAY,
                label=label,
                clock=clock,
            )
        except plan_writer.CannotPlan as error:
            log.warning("replay_day_not_planned", plan_date=str(plan_date), reason=str(error))
            continue
        await score_night(session_factory, plan_run_id=plan_run_id, fill=fill)
        day = await ladder(session_factory, plan_run_id)
        if day is None:
            log.warning("replay_day_not_scored", plan_date=str(plan_date))
            continue
        log.info("replay_day", **_as_log(day))
        days.append(day)
    return days


def summary(days: Sequence[DayLadder]) -> dict[str, object]:
    """Riders turned away a day, by starting count, and what the draft costs a night.

    `draft_minus_perfect_sd` is the day-to-day spread (standard deviation) of
    the gap between the draft and the perfect plan, and `_se` is that spread
    divided by the square root of the days: how big a gap between two plans this
    many days can tell from chance.
    """
    if not days:
        return {"days": 0}
    counts = sorted({which for day in days for which in day.turned_away})
    result: dict[str, object] = {"days": len(days)}
    for which in counts:
        result[which] = round(statistics.fmean(day.turned_away.get(which, 0.0) for day in days), 1)
    result["bikes_moved"] = round(statistics.fmean(day.bikes_moved for day in days), 1)
    result["stops"] = round(statistics.fmean(day.stops for day in days), 1)
    gaps = [day.turned_away[Which.DRAFT] - day.turned_away[Which.PERFECT] for day in days]
    if len(gaps) > 1:
        spread = statistics.stdev(gaps)
        result["draft_minus_perfect_sd"] = round(spread, 1)
        result["draft_minus_perfect_se"] = round(spread / len(gaps) ** 0.5, 1)
    return result


def _as_log(day: DayLadder) -> dict[str, object]:
    """A day's ladder as flat log fields."""
    return {
        "plan_date": str(day.plan_date),
        "stations": day.stations,
        "bikes_moved": day.bikes_moved,
        "stops": day.stops,
    } | {which: round(turned_away, 2) for which, turned_away in day.turned_away.items()}


def _moment(text: str) -> datetime.datetime:
    """A command-line time such as `2026-12-15T00:30Z`; it must name its time zone."""
    moment = datetime.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{text} has no time zone; end it with Z for UTC")
    return moment


def _stations(text: str) -> list[int]:
    """A command-line list of station ids, such as `213688169,4294967301`."""
    return [int(station_id) for station_id in text.split(",")]


def _parser() -> argparse.ArgumentParser:
    """The command line: one sub-command per step."""
    parser = argparse.ArgumentParser(prog="python -m velib.agent.rules_night", description=__doc__)
    steps = parser.add_subparsers(dest="step", required=True)
    plan_step = steps.add_parser("plan", help="forecast by the rules and plan, for one night")
    plan_step.add_argument("--stations", type=_stations, required=True)
    plan_step.add_argument("--as-of", type=_moment, help="the plan's clock; now if left out")
    plan_step.add_argument("--label")
    score_step = steps.add_parser("score", help="score a night's plans once the day has happened")
    score_step.add_argument("--plan-run", type=uuid.UUID, required=True)
    replay_step = steps.add_parser("replay", help="plan and score past days, each as of its 01:30")
    replay_step.add_argument("--stations", type=_stations, required=True)
    replay_step.add_argument("--first", type=datetime.date.fromisoformat, required=True)
    replay_step.add_argument("--days", type=int, required=True)
    replay_step.add_argument("--label", required=True)
    for step in (score_step, replay_step):
        step.add_argument(
            "--fill",
            type=scoring.Fill,
            choices=list(scoring.Fill),
            default=scoring.Fill.PER_MINUTE_SERVED,
        )
    return parser


async def _run(args: argparse.Namespace) -> None:
    """Run the chosen step and log what it did."""

    def now() -> datetime.datetime:
        """The wall clock, in UTC."""
        return datetime.datetime.now(datetime.UTC)

    engine = db.make_engine(config.DatabaseSettings().database_url)
    session_factory = db.make_session_factory(engine)
    try:
        if args.step == "plan":
            plan_run_id = await plan_night(
                session_factory,
                station_ids=args.stations,
                as_of=args.as_of or now(),
                run_kind=RunKind.LIVE,
                label=args.label,
                clock=now,
            )
            log.info("rules_night_planned", plan_run_id=str(plan_run_id))
        elif args.step == "score":
            scored = await score_night(session_factory, plan_run_id=args.plan_run, fill=args.fill)
            log.info("rules_night_scored", plan_run_id=str(args.plan_run), stations=scored)
        else:
            dates = [args.first + datetime.timedelta(days=day) for day in range(args.days)]
            days = await replay(
                session_factory,
                station_ids=args.stations,
                plan_dates=dates,
                label=args.label,
                fill=args.fill,
                clock=now,
            )
            log.info("replay_summary", fill=args.fill, **summary(days))
    finally:
        await engine.dispose()


def main() -> None:
    """Parse the command line and run the step."""
    args = _parser().parse_args()
    logs.configure_logging("INFO")
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
