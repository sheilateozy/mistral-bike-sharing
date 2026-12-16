"""Right report, for live reports: did each report hold up in the real rows after it? (spec, "How a live report is checked")

By code, from the real rows after the run's hour. Usual trips are the station's past
average for that clock hour and kind of day, as of the run's clock. Only the kinds that
send someone out are checked, each by its own rule in `CHECKS`, so a kind taken out of
the agent is taken out here by deleting its line:

- station_fault: from the hour on, until the usual trips add up to 3 (at most 24
  hours), there were no trips; or the station's state turned to not working within the
  24 hours.
- faulty_bikes, count N: over the next 24 hours, or up to the first truck move, the
  count at every 15-minute mark stayed at N or more (a dip between two hour ends
  shows bikes that were fine).
- access_blocked: over the next 3 hours, trips were at most 1 in 5 of the usual trips.

A report can't be checked when the usual trips in its hours come to less than 3, when a
truck came within 3 hours of a faulty_bikes report, or when an hour's rows are
incomplete; it is then counted apart (held None). A report whose hours are not all
built yet waits for a later write.

Each live run with a report of a checked kind gets one report_held_up row, once every
such report has its answer: value 1 when every report that could be checked held up,
0 when one didn't, None (counted apart) when none could be checked; each report's
answer is in details. The live score write runs this every hour.
"""

import dataclasses
import datetime
from collections.abc import Callable, Sequence
from typing import Any, Final

import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib.agent import readers, tables
from velib.agent.evals import eval_rows, store
from velib.agent.evals.score import SessionFactory
from velib.agent.evals.table import Eval
from velib.models import StationHour, StationStatus

log = structlog.get_logger()

QUARTER: Final = datetime.timedelta(minutes=15)
HOUR: Final = datetime.timedelta(hours=1)
LONGEST: Final = 24  # hours a report is ever looked at for
ENOUGH_USUAL: Final = 3.0  # usual trips a report's hours must add up to
TRUCK_TOO_SOON: Final = 3  # hours after a faulty_bikes report in which a truck stops the check
BLOCKED_HOURS: Final = 3
BLOCKED_SHARE: Final = 1 / 5
FULL_HOUR: Final = 4  # 15-minute flow rows in a complete hour


@dataclasses.dataclass(frozen=True)
class Hour:
    """One hour after the run, from its real rows.

    `trips` is pick-ups plus returns, None when the hour's rows are incomplete. `usual`
    is the usual trips for that clock hour and kind of day, None when there is no
    history. `bikes` is the lowest count at the hour's four 15-minute marks (its 15,
    30 and 45 past and its end), None when one of them is missing.
    """

    trips: int | None
    usual: float | None
    bikes: int | None
    out_of_service: bool
    truck: bool


@dataclasses.dataclass(frozen=True)
class Answer:
    """One report's answer: held up (True or False), or None when it can't be checked."""

    held: bool | None
    why: str
    hours: int


def _cant(why: str, hours: int) -> Answer:
    return Answer(None, why, hours)


def _incomplete(hours: Sequence[Hour]) -> bool:
    return any(hour.trips is None or hour.usual is None for hour in hours)


def _station_fault(_count: int | None, hours: Sequence[Hour]) -> Answer | None:
    """No trips until the usual trips add up to 3 (24 hours at most), or a closed state."""
    usual = 0.0
    looked = 0
    for hour in hours[:LONGEST]:
        looked += 1
        if hour.trips is None or hour.usual is None:
            return _cant("an hour's rows are incomplete", looked)
        usual += hour.usual
        if usual >= ENOUGH_USUAL:
            break
    else:
        if len(hours) < LONGEST:
            return None
        return _cant(f"the usual trips came to {usual:.1f}, under 3, in 24 hours", looked)
    window = hours[:looked]
    trips = sum(hour.trips or 0 for hour in window)
    if trips == 0:
        return Answer(
            True, f"no trips in the {looked} hours the usual trips took to reach 3", looked
        )
    if len(hours) < LONGEST:
        return None
    if any(hour.out_of_service for hour in hours[:LONGEST]):
        return Answer(True, "the station's state turned to not working within 24 hours", looked)
    return Answer(
        False, f"{trips} trips in the {looked} hours the usual trips took to reach 3", looked
    )


def _faulty_bikes(count: int | None, hours: Sequence[Hour]) -> Answer | None:
    """The count never fell below N over 24 hours, or up to the first truck move."""
    floor = count or 0
    truck = next((at for at, hour in enumerate(hours[:LONGEST]) if hour.truck), None)
    if truck is not None and truck < TRUCK_TOO_SOON:
        return _cant(f"a truck came within {TRUCK_TOO_SOON} hours", truck)
    if truck is None and len(hours) < LONGEST:
        return None
    window = hours[: LONGEST if truck is None else truck]
    if _incomplete(window) or any(hour.bikes is None for hour in window):
        return _cant("an hour's rows are incomplete", len(window))
    usual = sum(hour.usual or 0.0 for hour in window)
    if usual < ENOUGH_USUAL:
        return _cant(f"the usual trips came to {usual:.1f}, under 3", len(window))
    lowest = min(hour.bikes or 0 for hour in window)
    if lowest < floor:
        return Answer(False, f"the count fell to {lowest}, below {floor}", len(window))
    return Answer(True, f"the count stayed at {floor} or more, lowest {lowest}", len(window))


def _access_blocked(_count: int | None, hours: Sequence[Hour]) -> Answer | None:
    """Trips at most 1 in 5 of the usual trips over the next 3 hours."""
    if len(hours) < BLOCKED_HOURS:
        return None
    window = hours[:BLOCKED_HOURS]
    if _incomplete(window):
        return _cant("an hour's rows are incomplete", BLOCKED_HOURS)
    usual = sum(hour.usual or 0.0 for hour in window)
    if usual < ENOUGH_USUAL:
        return _cant(f"the usual trips came to {usual:.1f}, under 3", BLOCKED_HOURS)
    trips = sum(hour.trips or 0 for hour in window)
    held = trips <= usual * BLOCKED_SHARE
    return Answer(held, f"{trips} trips in 3 hours against {usual:.1f} usual", BLOCKED_HOURS)


# The kinds checked, each with its rule. The others send nobody out and aren't checked.
CHECKS: Final[dict[str, Callable[[int | None, Sequence[Hour]], Answer | None]]] = {
    "station_fault": _station_fault,
    "faulty_bikes": _faulty_bikes,
    "access_blocked": _access_blocked,
}


def check(kind: str, count: int | None, hours: Sequence[Hour]) -> Answer | None:
    """One report's answer from the hours after its run, first first; None to wait or not checked.

    `hours` are the hours ending 1, 2, ... hours after the run's clock that are built so
    far: an hour that is built but missing its rows is given with `trips` None.
    """
    rule = CHECKS.get(kind)
    return None if rule is None else rule(count, hours)


async def write_held_up_rows(session_factory: SessionFactory) -> int:
    """Check every live run's reports that have no row yet; write the rows now due; give how many."""
    decision, run = tables.StationDecision, tables.AgentRun
    already = sqlalchemy.select(Eval.eval_id).where(
        Eval.metric == "report_held_up", Eval.agent_run_id == decision.agent_run_id
    )
    rows = []
    async with session_factory() as session:
        built = await session.scalar(sqlalchemy.select(sqlalchemy.func.max(StationHour.ts)))
        if built is None:
            return 0
        found = await session.scalars(
            sqlalchemy.select(decision)
            .join(run, run.agent_run_id == decision.agent_run_id)
            .where(
                run.run_kind == tables.RunKind.LIVE,
                decision.source == tables.DecisionSource.AGENT,
                ~sqlalchemy.exists(already),
            )
            .order_by(decision.clock, decision.station_id)
        )
        for made in found.all():
            reports = [report for report in made.reports if report["kind"] in CHECKS]
            if not reports:
                continue
            hours = await _hours_after(session, made.station_id, made.clock, built)
            answers = [
                check(report["kind"], report.get("faulty_bikes_count"), hours) for report in reports
            ]
            if any(answer is None for answer in answers):
                continue
            rows.append(_row(made, reports, [answer for answer in answers if answer]))
    if rows:
        await store.save_rows(session_factory, rows)
    log.info("held_up_rows_written", rows=len(rows))
    return len(rows)


def _row(
    made: tables.StationDecision, reports: Sequence[dict[str, Any]], answers: Sequence[Answer]
) -> eval_rows.EvalRow:
    """One run's report_held_up row: 1 if every checked report held, None if none could be checked."""
    checked = [answer.held for answer in answers if answer.held is not None]
    value = None if not checked else (1 if all(checked) else 0)
    return eval_rows.report_held_up(
        made.agent_run_id,
        made.clock,
        value,
        [
            {
                "kind": report["kind"],
                "faulty_bikes_count": report.get("faulty_bikes_count"),
                "held": answer.held,
                "why": answer.why,
                "hours": answer.hours,
            }
            for report, answer in zip(reports, answers, strict=True)
        ],
    )


def _lowest(counts: Sequence[int | None]) -> int | None:
    """The lowest of the counts, or None when one is missing."""
    known = [count for count in counts if count is not None]
    return min(known) if len(known) == len(counts) else None


async def _hours_after(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station: int,
    clock: datetime.datetime,
    built: datetime.datetime,
) -> list[Hour]:
    """The hours ending 1 to 24 hours after `clock` that are built by `built`, as `Hour`s."""
    ends = [clock + step * HOUR for step in range(1, LONGEST + 1) if clock + step * HOUR <= built]
    found = await session.scalars(
        sqlalchemy.select(StationHour).where(
            StationHour.station_id == station, StationHour.ts.in_(ends)
        )
    )
    rows = {row.ts: row for row in found}
    counts = await session.execute(
        sqlalchemy.select(StationStatus.ts, StationStatus.bikes).where(
            StationStatus.station_id == station,
            StationStatus.ts > clock,
            StationStatus.ts <= clock + LONGEST * HOUR,
        )
    )
    marks = {row.ts: row.bikes for row in counts}
    calendar = await readers.calendar_hours(session, ends)
    usual = await readers.usual_hours(session, [station], clock)
    hours = []
    for end in ends:
        day = calendar.get(end)
        seen = usual.get((station, day.paris_hour, day.working_day)) if day else None
        usual_trips = (
            seen.pickups + seen.returns
            if seen and seen.pickups is not None and seen.returns is not None
            else None
        )
        row = rows.get(end)
        complete = row is not None and row.flow_marks == FULL_HOUR and row.pickups is not None
        hours.append(
            Hour(
                trips=(row.pickups or 0) + (row.returns or 0) if complete and row else None,
                usual=usual_trips,
                bikes=_lowest([marks.get(end - step * QUARTER) for step in range(4)]),
                out_of_service=bool(row and row.marks_out_of_service > 0),
                truck=bool(row and (row.truck_in or 0) + (row.truck_out or 0) > 0),
            )
        )
    return hours
