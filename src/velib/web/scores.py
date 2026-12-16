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

from velib.agent.tables import AgentRun, RunKind
from velib.web import evals, judged, schemas

type Session = sqlalchemy.ext.asyncio.AsyncSession

logger = logging.getLogger(__name__)

# The metrics the view reads; every other row of the set is left alone.
METRICS: Final = (
    "day_saves",
    "period_saves",
    "trace_judge",
    "grounding",
    "report_key",
    "forecast_accuracy",
)
PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
SERIES: Final = ("bikes", "pickups", "returns")
STEPS: Final = ("1", "2", "3")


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
    """A day_saves row: the day's riders saved, with the agent and with code alone."""
    if row.paris_day is None or row.value is None or not math.isfinite(row.value):
        raise _Odd("a day row needs its day and value")
    code = _number(_mapping(row.details)["code"])
    return schemas.DaySaves(paris_day=row.paris_day, agent=row.value, code=code)


def _period(row: _Row) -> tuple[float, float]:
    """A period_saves row: the agent's and code's totals over the set."""
    if row.value is None or not math.isfinite(row.value):
        raise _Odd("a period row needs its value")
    return row.value, _number(_mapping(row.details)["code"])


def saves(rows: list[_Row]) -> schemas.Saves | None:
    """Riders saved: the period row's totals if there is one, else the days' sums."""
    days = _kept((r for r in rows if r.metric == "day_saves"), _day)
    periods = _kept((r for r in rows if r.metric == "period_saves"), _period)
    if not days and not periods:
        return None
    agent, code = periods[0] if periods else (sum(d.agent for d in days), sum(d.code for d in days))
    return schemas.Saves(agent=agent, code=code, days=sorted(days, key=lambda day: day.paris_day))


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


def _reports(row: _Row) -> list[schemas.ReportCheck]:
    """A report_key row: its checked reports, then its missed problems."""
    if row.paris_day is None:
        raise _Odd("a report_key row needs its day")
    details = _mapping(row.details)
    found = [(report, report["verdict"]) for report in map(_mapping, _list(details["reports"]))] + [
        (report, "missed") for report in map(_mapping, _list(details.get("missed", [])))
    ]
    return [
        schemas.ReportCheck(
            paris_day=row.paris_day,
            station_id=int(_number(report["station_id"])),
            name=_text(report["name"]),
            kind=_text(report["kind"]),
            from_=report.get("from"),
            until=report.get("until"),
            verdict=verdict,
            why=report.get("why"),
        )
        for report, verdict in found
    ]


def reports(rows: list[_Row]) -> list[schemas.ReportCheck] | None:
    """Each day's checked reports, then the problems no report named."""
    days = _kept((r for r in rows if r.metric == "report_key"), _reports)
    return [report for day in days for report in day] if days else None


def _forecast(row: _Row) -> schemas.ForecastAccuracy:
    """The forecast_accuracy row: more_accurate for each series, 1 to 3 hours ahead."""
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
    )


def _paris_day(row: _Row) -> datetime.date | None:
    """The Paris day a row is for: its own day, or its run's hour's, as the hour view names it."""
    if row.paris_day is not None:
        return row.paris_day
    return None if row.clock is None else row.clock.astimezone(PARIS).date()


def _on(rows: list[_Row], day: datetime.date) -> list[_Row]:
    """The rows of one Paris day; a period row covers several days, so it is left out.

    The forecast row stays: it is the set's one figure, with no day of its own.
    """
    return [
        row
        for row in rows
        if row.metric == "forecast_accuracy"
        or (row.metric != "period_saves" and _paris_day(row) == day)
    ]


async def scores(
    session: Session, kind: RunKind, label: str | None, day: datetime.date | None = None
) -> schemas.Scores:
    """Everything the Scores view shows for run set (`kind`, `label`), or for one of its days."""
    rows = await _rows(session, kind, label) if await evals.present(session) else []
    # A day is finished once its whole-day row is written, after its last hour is built.
    finished = sorted(
        {d.paris_day for d in _kept((r for r in rows if r.metric == "day_saves"), _day)}
    )
    if day is not None:
        rows = _on(rows, day)
    sound = _kept((r for r in rows if r.metric == "trace_judge"), _judged)
    # The set's own row: every figure on the view is for the set's own days.
    forecast = _kept((r for r in rows if r.metric == "forecast_accuracy"), _forecast)
    return schemas.Scores(
        run_kind=kind,
        label=label,
        day=day,
        finished_days=finished,
        saves=saves(rows),
        sound=sound or None,
        grounded=grounded(rows),
        reports=reports(rows),
        forecast=forecast[0] if forecast else None,
    )
