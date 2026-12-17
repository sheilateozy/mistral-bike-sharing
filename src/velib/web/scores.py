"""The Scores view's read: one run set's score rows from agent.evals.

The eval build writes the rows (spec, "The score rows"); the page only reads them. A
part whose rows aren't there yet is None, and the page leaves it out. A row whose
details don't have the shape the spec gives is left out too, with a warning, so one odd
row never fails the whole view.
"""

import datetime
import logging
import math
import uuid
import zoneinfo
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final

import pydantic
import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent.tables import AgentRun, RunKind, StationDecision
from velib.web import schemas
from velib.web.activity import reading
from velib.web.judging import evals, judged, kinds

type Session = sqlalchemy.ext.asyncio.AsyncSession

logger = logging.getLogger(__name__)

# The metrics the view reads; every other row of the set is left alone.
METRICS: Final = (
    "day_saves",
    "period_saves",
    "trace_judge",
    "grounding",
    "forecast_accuracy",
)
PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
SERIES: Final = ("bikes", "pickups", "returns")
STEPS: Final = ("1", "2", "3")
# The most examples the view shows of one verdict.
EXAMPLES: Final = 3


class _Row(pydantic.BaseModel):
    """One agent.evals row as read, with the station and hour of its run if it has one."""

    metric: str
    agent_run_id: uuid.UUID | None
    paris_day: datetime.date | None
    clock: datetime.datetime | None
    value: float | None
    details: Any
    station_id: int | None


class _Odd(ValueError):
    """A row whose details don't have the spec's shape."""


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


async def _rows(session: Session, kind: RunKind, label: str | None) -> list[_Row]:
    """The set's rows of `METRICS`, with each run's station; run rows in their run's hour order."""
    table = evals.EVALS
    found = await session.execute(
        sqlalchemy.select(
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
            table.c.metric.in_(METRICS),
            # A rerun hour replaces its decisions but keeps the old runs: those no longer count.
            sqlalchemy.or_(
                table.c.agent_run_id.is_(None),
                table.c.agent_run_id.in_(
                    sqlalchemy.select(StationDecision.agent_run_id).where(
                        StationDecision.agent_run_id.is_not(None)
                    )
                ),
            ),
            evals._same_set(kind, label),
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


def _period(row: _Row) -> float:
    """A period_saves row: the riders saved over the set."""
    if row.value is None or not math.isfinite(row.value):
        raise _Odd("a period row needs its value")
    return row.value


def saves(rows: list[_Row]) -> schemas.Saves | None:
    """Riders saved: the period row's total if there is one, else the days' sums."""
    days = _kept((r for r in rows if r.metric == "day_saves"), _day)
    periods = _kept((r for r in rows if r.metric == "period_saves"), _period)
    if not days and not periods:
        return None
    return schemas.Saves(
        agent=periods[0] if periods else sum(day.agent for day in days),
        days=sorted(days, key=lambda day: day.paris_day),
    )


def _judged(row: _Row) -> schemas.Judged:
    """A trace_judge row: its run's station and hour, and the move's and reports' verdicts."""
    if row.agent_run_id is None or row.clock is None or row.station_id is None:
        raise _Odd("a judged row needs its run")
    move, reports = judged.judgement(row.details)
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
    """The facts of the set's runs: how many their sources backed, and the ones that failed."""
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


def _forecast(row: _Row) -> schemas.ForecastAccuracy:
    """The forecast_accuracy row: more_accurate for each series and step, and the ranges."""
    details = _mapping(row.details)
    first, last = details.get("first_day"), details.get("last_day")
    return schemas.ForecastAccuracy(
        days=int(_number(details["days"])),
        first_day=None if first is None else datetime.date.fromisoformat(_text(first)),
        last_day=None if last is None else datetime.date.fromisoformat(_text(last)),
        rows=[
            schemas.AccuracyRow(
                series=series,
                more_accurate=[
                    _maybe_number(_mapping(_mapping(details[series])[step]).get("more_accurate"))
                    for step in STEPS
                ],
            )
            for series in SERIES
        ],
        ranges=None if details.get("ranges") is None else _ranges(_mapping(details["ranges"])),
    )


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
            move=reading.move(row.direction, row.bikes_needed, row.by_when),
            reported=[kinds.kind_of(str(r.get("kind", ""))).title for r in reports],
        )
    return decided


def _picked(runs: list[schemas.Judged], did: Callable[[schemas.Judged], bool]) -> list[uuid.UUID]:
    """Up to `EXAMPLES` runs, by the fixed rule (spec, "Agent judgement").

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


def _paris_day(clock: datetime.datetime) -> datetime.date:
    """The Paris day an hour's clock falls on."""
    return clock.astimezone(PARIS).date()


def _in_scope(row: _Row, day: datetime.date) -> bool:
    """Whether `row` belongs to Paris day `day` alone.

    A day's row counts by its day, a run's row by its hour. The set's whole-period total
    is never a day's. Forecast rows are chosen apart, by `_accuracy`.
    """
    if row.metric in ("period_saves", "forecast_accuracy"):
        return False
    if row.paris_day is not None:
        return row.paris_day == day
    return row.clock is not None and _paris_day(row.clock) == day


def _covers_only(row: _Row, day: datetime.date) -> bool:
    """Whether a forecast row's own days are `day` and no other."""
    details = row.details if isinstance(row.details, Mapping) else {}
    return details.get("first_day") == details.get("last_day") == day.isoformat()


def _accuracy(rows: list[_Row], day: datetime.date | None) -> schemas.ForecastAccuracy | None:
    """The forecast accuracy for the scope, never simply the first row found.

    The set has one row for all its days (no `paris_day`) and, once scored again, one for
    each Paris day. A day reads its own row; a set scored before those rows existed lends
    its one row only when it covers that day alone. With no day, the set's own row.
    """
    found = [row for row in rows if row.metric == "forecast_accuracy"]
    whole = [row for row in found if row.paris_day is None]
    if day is None:
        chosen = whole
    else:
        chosen = [row for row in found if row.paris_day == day] or [
            row for row in whole if _covers_only(row, day)
        ]
    kept = _kept(chosen, _forecast)
    return kept[0] if kept else None


async def scores(
    session: Session, kind: RunKind, label: str | None, day: datetime.date | None = None
) -> schemas.Scores:
    """Everything the Scores view shows for run set (`kind`, `label`).

    `day` is the scope: with a Paris day, every figure is that day's runs' alone; with
    none, the whole set's.
    """
    rows = await _rows(session, kind, label) if await evals.present(session) else []
    accuracy = _accuracy(rows, day)
    # A day's row is written once all its hours are run and judged, so the newest day
    # with one is how far the set's scores go, whatever day is shown.
    updated_to = max(
        (row.paris_day for row in rows if row.metric == "day_saves" and row.paris_day), default=None
    )
    if day is not None:
        rows = [row for row in rows if _in_scope(row, day)]
    sound = _kept((r for r in rows if r.metric == "trace_judge"), _judged)
    decided = await _decided(session, [run.agent_run_id for run in sound])
    sound = [run.model_copy(update={"decided": decided.get(run.agent_run_id)}) for run in sound]
    return schemas.Scores(
        run_kind=kind,
        label=label,
        updated_to=updated_to,
        saves=saves(rows),
        sound=sound or None,
        examples=examples(sound) if sound else None,
        grounded=grounded(rows),
        forecast=accuracy,
    )
