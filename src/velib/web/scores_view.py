"""The Scores view's read: the score rows of one week's run sets from agent.evals.

The development week is one set a day, so the view reads several sets together: every
figure is over all of them. The live week is the live set and the past sets (the week's
hours before the live job started, run afterwards), read together the same way, each
day and each forecast counted once.

The evals write the rows (velib.evals.saving); the page only reads them. A part whose
rows aren't there yet is None, and the page leaves it out. A row whose details don't
have the shape the writer gives is left out too, with a warning, so one odd
row never fails the whole view.
"""

import datetime
import logging
import math
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Final

import pydantic
import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent.tables import AgentRun, RunKind, StationDecision
from velib.web import schemas, tab_run_sets
from velib.web.hour_view import day_total, judge_verdict, read_hour, report_kinds

type Session = sqlalchemy.ext.asyncio.AsyncSession

logger = logging.getLogger(__name__)

# The metrics the view reads; every other row of the set is left alone.
METRICS: Final = (
    "day_saves",
    "trace_judge",
    "grounding",
    "forecast_accuracy",
)
SERIES: Final = ("bikes", "pickups", "returns")
STEPS: Final = ("1", "2", "3")
# The most examples the view shows of one verdict.
EXAMPLES: Final = 3


class _Row(pydantic.BaseModel):
    """One agent.evals row as read, with the station and hour of its run if it has one."""

    run_kind: RunKind
    metric: str
    agent_run_id: uuid.UUID | None
    paris_day: datetime.date | None
    clock: datetime.datetime | None
    value: float | None
    details: Any
    station_id: int | None


class _Odd(ValueError):
    """A row whose details don't have the writer's shape."""


def _number(value: object) -> float:
    """A finite number from a row's details, or `_Odd`."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise _Odd(f"not a number: {value!r}")
    return float(value)


def _maybe_number(value: object) -> float | None:
    """A finite number or None from a row's details, or `_Odd`."""
    return None if value is None else _number(value)


def _text(value: object) -> str:
    """A string from a row's details, or `_Odd`."""
    if not isinstance(value, str):
        raise _Odd(f"not text: {value!r}")
    return value


def _mapping(value: object) -> Mapping[str, Any]:
    """A JSON object from a row's details, or `_Odd`."""
    if not isinstance(value, Mapping):
        raise _Odd(f"not an object: {value!r}")
    return value


def _list(value: object) -> list[Any]:
    """A JSON list from a row's details, or `_Odd`."""
    if not isinstance(value, list):
        raise _Odd(f"not a list: {value!r}")
    return value


def _kept[T](rows: Iterable[_Row], read: Callable[[_Row], T]) -> list[T]:
    """`read(row)` for each row, leaving out (and logging) the rows of another shape."""
    kept: list[T] = []
    for row in rows:
        try:
            kept.append(read(row))
        except (_Odd, KeyError, ValueError, TypeError, OverflowError) as error:
            logger.warning("Left out a %s row of another shape: %s", row.metric, error)
    return kept


async def _rows(
    session: Session,
    source: schemas.SourceName,
    labels: Sequence[str],
    metrics: Sequence[str] = METRICS,
) -> list[_Row]:
    """The sets' rows of `metrics`, with each run's station; run rows in their run's hour order.

    Development reads the replay sets of `labels`; the live tab, the live set and the
    past sets together (`tab_run_sets`).
    """
    table = day_total.EVALS
    found = await session.execute(
        sqlalchemy.select(
            table.c.run_kind,
            table.c.metric,
            table.c.agent_run_id,
            table.c.paris_day,
            sqlalchemy.func.coalesce(table.c.clock, AgentRun.clock).label("clock"),
            table.c.value,
            table.c.details,
            AgentRun.station_id,
        )
        .outerjoin(AgentRun, AgentRun.agent_run_id == table.c.agent_run_id)
        .where(
            table.c.metric.in_(metrics),
            # A rerun hour replaces its decisions but keeps the old runs: those no longer count.
            sqlalchemy.or_(
                table.c.agent_run_id.is_(None),
                table.c.agent_run_id.in_(
                    sqlalchemy.select(StationDecision.agent_run_id).where(
                        StationDecision.agent_run_id.is_not(None)
                    )
                ),
            ),
            tab_run_sets.shown("live", table.c.run_kind, table.c.label)
            if source == "live"
            else sqlalchemy.and_(table.c.run_kind == RunKind.REPLAY, table.c.label.in_(labels)),
        )
        .order_by(
            table.c.metric,
            table.c.paris_day,
            sqlalchemy.func.coalesce(table.c.clock, AgentRun.clock),
            AgentRun.station_id,
        )
    )
    return [
        _Row(
            run_kind=row.run_kind,
            metric=row.metric,
            agent_run_id=row.agent_run_id,
            paris_day=row.paris_day,
            clock=row.clock,
            value=None if row.value is None else float(row.value),
            details=row.details,
            station_id=row.station_id,
        )
        for row in found
    ]


def _day(row: _Row) -> schemas.DaySaves:
    """A day_saves row: the day's riders saved."""
    if row.paris_day is None or row.value is None or not math.isfinite(row.value):
        raise _Odd("a day row needs its day and value")
    return schemas.DaySaves(paris_day=row.paris_day, agent=row.value)


def saves(rows: list[_Row]) -> schemas.Saves | None:
    """Riders saved: each day's, oldest first, and their sum."""
    days = _kept((r for r in rows if r.metric == "day_saves"), _day)
    if not days:
        return None
    return schemas.Saves(
        agent=sum(day.agent for day in days),
        days=sorted(days, key=lambda day: day.paris_day),
    )


def _judged(row: _Row) -> schemas.Judged:
    """A trace_judge row: its run's station and hour, and the move's and reports' verdicts."""
    if row.agent_run_id is None or row.clock is None or row.station_id is None:
        raise _Odd("a judged row needs its run")
    move, reports = judge_verdict.judgement(row.details)
    return schemas.Judged(
        agent_run_id=row.agent_run_id,
        clock=row.clock,
        station_id=row.station_id,
        move=move,
        reports=reports,
    )


def _claims(row: _Row) -> list[tuple[bool, schemas.FailedClaim]]:
    """A grounding row's claims: whether each is backed, and each as a failed claim."""
    if row.agent_run_id is None or row.clock is None or row.station_id is None:
        raise _Odd("a grounding row needs its run")
    claims = []
    for claim in map(_mapping, _list(_mapping(row.details)["claims"])):
        supported = claim["supported"]
        if not isinstance(supported, bool):
            raise _Odd(f"supported is yes or no, not {supported!r}")
        why = claim.get("why")
        claims.append(
            (
                supported,
                schemas.FailedClaim(
                    agent_run_id=row.agent_run_id,
                    clock=row.clock,
                    station_id=row.station_id,
                    text=_text(claim["text"]),
                    why=None if why is None else _text(why),
                ),
            )
        )
    return claims


def grounded(rows: list[_Row]) -> schemas.Grounded | None:
    """The facts of the sets' runs: how many their sources backed, and the ones that failed."""
    claims = [
        claim
        for run in _kept((r for r in rows if r.metric == "grounding"), _claims)
        for claim in run
    ]
    if not claims:
        return None
    return schemas.Grounded(
        claims=len(claims),
        supported=sum(supported for supported, _ in claims),
        failed=[claim for supported, claim in claims if not supported],
    )


class _Accuracy(pydantic.BaseModel):
    """A forecast_accuracy row: each series' average misses by step, and the ranges."""

    run_kind: RunKind
    days: int
    first_day: datetime.date | None
    last_day: datetime.date | None
    # For each series and step: Timestral's average miss and the baseline's, None with no case.
    misses: dict[str, list[tuple[float, float] | None]]
    ranges: list[schemas.SeriesRanges] | None


def _accuracy(row: _Row) -> _Accuracy:
    """What a forecast_accuracy row holds."""
    details = _mapping(row.details)
    first, last = details.get("first_day"), details.get("last_day")

    def missed(series: str, step: str) -> tuple[float, float] | None:
        cell = _mapping(_mapping(details[series])[step])
        timestral, averages = _maybe_number(cell["timestral"]), _maybe_number(cell["averages"])
        return None if timestral is None or averages is None else (timestral, averages)

    return _Accuracy(
        run_kind=row.run_kind,
        days=int(_number(details["days"])),
        first_day=None if first is None else datetime.date.fromisoformat(_text(first)),
        last_day=None if last is None else datetime.date.fromisoformat(_text(last)),
        misses={series: [missed(series, step) for step in STEPS] for series in SERIES},
        ranges=None if details.get("ranges") is None else _ranges(_mapping(details["ranges"])),
    )


def _more_accurate(misses: Iterable[tuple[float, float] | None]) -> float | None:
    """How much smaller Timestral's average miss is than the baseline's, in percent.

    Over several sets, from the mean of their average misses: every set counts the same.
    Never the mean of their percentages, which a day with a tiny baseline miss would swing.
    """
    found = [pair for pair in misses if pair is not None]
    averages = sum(averages for _, averages in found)
    if not averages:
        return None
    return round((averages - sum(timestral for timestral, _ in found)) / averages * 100, 6)


def forecast(rows: list[_Row]) -> schemas.ForecastAccuracy | None:
    """The forecast accuracy over the sets, from each set's own row.

    A set has one row for all its days (no `paris_day`), read here, and one for each of
    its Paris days, left alone.

    The live set's row holds every forecast made live on its days, so a past set's row
    whose first day falls within them is left out: no forecast counts twice.
    """
    read = _kept(
        (r for r in rows if r.metric == "forecast_accuracy" and r.paris_day is None), _accuracy
    )
    live = [(f.first_day, f.last_day) for f in read if f.run_kind == RunKind.LIVE]
    sets = [
        found
        for found in read
        if found.run_kind == RunKind.LIVE
        or not any(
            first and last and found.first_day and first <= found.first_day <= last
            for first, last in live
        )
    ]
    if not sets:
        return None
    with_ranges = [found.ranges for found in sets if found.ranges is not None]
    return schemas.ForecastAccuracy(
        days=sum(found.days for found in sets),
        first_day=min((f.first_day for f in sets if f.first_day), default=None),
        last_day=max((f.last_day for f in sets if f.last_day), default=None),
        rows=[
            schemas.AccuracyRow(
                series=series,
                more_accurate=[
                    _more_accurate(found.misses[series][step] for found in sets)
                    for step in range(len(STEPS))
                ],
            )
            for series in SERIES
        ],
        ranges=[_together(some) for some in zip(*with_ranges, strict=True)] or None,
    )


def _together(some: Sequence[schemas.SeriesRanges]) -> schemas.SeriesRanges:
    """One series' forecasts of several sets, from the lowest middle to the highest.

    The middle isn't saved, so it's halfway between the two ends of the 10% range.
    """
    hours = [hour for one in some for hour in one.hours]
    if len(some) > 1:
        hours.sort(key=lambda hour: hour.levels[2] + hour.levels[3])
    return schemas.SeriesRanges(series=some[0].series, hours=hours)


def _ranges(saved: Mapping[str, Any]) -> list[schemas.SeriesRanges]:
    """Each series' forecasts from the row's short lists: station, clock, real number, levels."""
    return [
        schemas.SeriesRanges(
            series=series,
            hours=[
                schemas.RangedForecast(station_id=station_id, clock=clock, real=real, levels=levels)
                for station_id, clock, real, *levels in _list(saved[series])
            ],
        )
        for series in SERIES
    ]


async def _decided(session: Session, run_ids: list[uuid.UUID]) -> dict[uuid.UUID, schemas.Decided]:
    """What each run decided."""
    if not run_ids:
        return {}
    found = await session.scalars(
        sqlalchemy.select(StationDecision).where(StationDecision.agent_run_id.in_(run_ids))
    )
    decided: dict[uuid.UUID, schemas.Decided] = {}
    for row in found:
        if row.agent_run_id is None:
            continue
        reports = [r for r in row.reports or [] if isinstance(r, Mapping)]
        decided[row.agent_run_id] = schemas.Decided(
            move=read_hour.move(row.direction, row.bikes_needed, row.by_when),
            reported=[report_kinds.kind_of(str(r.get("kind", ""))).title for r in reports],
        )
    return decided


def _picked(runs: list[schemas.Judged], did: Callable[[schemas.Judged], bool]) -> list[uuid.UUID]:
    """Up to `EXAMPLES` runs, by a fixed rule.

    Runs that did something come first, newest first (station order within an hour),
    and a station isn't repeated while another is left.
    """
    ordered = sorted(runs, key=lambda run: (-run.clock.timestamp(), run.station_id))
    picked: list[schemas.Judged] = []
    for want, fresh in ((True, True), (False, True), (True, False), (False, False)):
        for run in ordered:
            if len(picked) == EXAMPLES:
                break
            seen = {p.station_id for p in picked}
            if run not in picked and did(run) == want and not (fresh and run.station_id in seen):
                picked.append(run)
    return [run.agent_run_id for run in picked]


def examples(judged: list[schemas.Judged]) -> schemas.Examples:
    """The example runs of each verdict: moving bikes, or filing a report, counts as doing something."""

    def moved(run: schemas.Judged) -> bool:
        return run.decided is not None and run.decided.move.bikes_needed > 0

    def reported(run: schemas.Judged) -> bool:
        return run.decided is not None and bool(run.decided.reported)

    with_reports = [run for run in judged if run.reports is not None]
    return schemas.Examples(
        move_sound=_picked([r for r in judged if r.move.sound], moved),
        move_weak=_picked([r for r in judged if not r.move.sound], moved),
        reports_sound=_picked([r for r in with_reports if r.reports and r.reports.sound], reported),
        reports_weak=_picked(
            [r for r in with_reports if r.reports and not r.reports.sound], reported
        ),
    )


async def _read(
    session: Session,
    source: schemas.SourceName,
    labels: Sequence[str],
    metrics: Sequence[str] = METRICS,
) -> list[_Row]:
    """The rows of `_rows`, with each day counted once on the live tab.

    A Paris day with a past set takes its day_saves from the past set alone: scored with
    the live hours joined in, it is the whole day's. The live set's row of that day is
    left out.
    """
    if not await day_total.present(session):
        return []
    rows = await _rows(session, source, labels, metrics)
    if source != "live":
        return rows
    past = await tab_run_sets.past_days(session)
    return [
        row
        for row in rows
        if not (
            row.metric == "day_saves" and row.run_kind == RunKind.LIVE and row.paris_day in past
        )
    ]


async def day_saves(
    session: Session, source: schemas.SourceName, labels: Sequence[str]
) -> list[schemas.DaySaves]:
    """Riders saved on each scored day of the run sets of `labels`, oldest first.

    On the live tab (no label), the week's: the live set's and the past sets'.
    """
    found = saves(await _read(session, source, labels, ("day_saves",)))
    return found.days if found else []


async def scores(
    session: Session, source: schemas.SourceName, labels: Sequence[str]
) -> schemas.Scores:
    """Everything the Scores view shows, over all the run sets of `labels` together.

    Each label holds its own days. On the live tab (no label), the week: the live set
    and the past sets.
    """
    rows = await _read(session, source, labels)
    sound = _kept((r for r in rows if r.metric == "trace_judge"), _judged)
    decided = await _decided(session, [run.agent_run_id for run in sound])
    sound = [run.model_copy(update={"decided": decided.get(run.agent_run_id)}) for run in sound]
    saved = saves(rows)
    return schemas.Scores(
        # A day's row is written once all its hours are run and judged, so the newest
        # day with one is how far the scores go.
        updated_to=saved.days[-1].paris_day if saved else None,
        saves=saved,
        sound=sound or None,
        examples=examples(sound) if sound else None,
        grounded=grounded(rows),
        forecast=forecast(rows),
    )
