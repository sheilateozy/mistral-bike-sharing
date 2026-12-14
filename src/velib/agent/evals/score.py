"""Score every saved decision of one replay label, and write the results files.

For each station and clock the agent answered, the real riders of the next 3 hours
are played against the real count at the clock (see `replay.play`) under four
moves: none, code's proposal, the agent's answer, and the best with hindsight. The
averages rung makes its own need list for the same clocks and is played the same
way. Hidden riders (the minutes a station sat empty or full) are estimated in five
ways, so each result shows how much it leans on that estimate.

Reads only. Writes four files: `decisions.csv` (one row per decision, estimate and
rung), `averages.csv`, `whole_day.csv`, `summary.json` and `report.md`.
"""

import asyncio
import dataclasses
import datetime
import pathlib
import re
import uuid
import zoneinfo
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final, Literal

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent import readers, tables
from velib.agent.evals import report, rungs
from velib.agent.evals.replay import NO_MOVE, HourRiders, Move, TurnedAway, hour_riders, play
from velib.agent.job.needs import STEPS
from velib.agent.job.settings import job_settings
from velib.models import StationHour

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Usual = Mapping[tuple[int, int, bool], readers.UsualHour]
type Row = dict[str, Any]

HOUR: Final = datetime.timedelta(hours=1)
PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
HELD_OUT: Final = (datetime.date(2026, 12, 12), datetime.date(2026, 12, 18))
RUNGS: Final = ("no_move", "code", "agent", "hindsight")
# A whole-day change is applied only if none was applied at the station this long before.
GAP_HOURS: Final = 2
_CITATION: Final = re.compile(r"\[(?:q|w)\d+\]")


@dataclasses.dataclass(frozen=True)
class FillRule:
    """One way to estimate the riders of the minutes a station sat empty or full.

    `source` is the usual rate it scales: `served` is riders per minute the station
    could serve them (`readers.served_rates`), `seen` the mean of the hours in which
    demand was seen (`readers.usual_hours`, the averages forecast). None adds no
    hidden riders at all: the count of riders seen, a floor.
    """

    name: str
    source: Literal["served", "seen"] | None
    scale: float


FILLS: Final = (
    FillRule("served_rate", "served", 1.0),
    FillRule("served_rate_x0.5", "served", 0.5),
    FillRule("served_rate_x1.5", "served", 1.5),
    FillRule("seen_hours", "seen", 1.0),
    FillRule("none", None, 0.0),
)
MAIN_FILL: Final = FILLS[0].name


@dataclasses.dataclass(frozen=True)
class Usuals:
    """The two usual rates, each as of one moment."""

    served: Usual
    seen: Usual

    def rate(self, rule: FillRule, key: tuple[int, int, bool]) -> tuple[float | None, float | None]:
        """The usual pick-ups and returns per hour that `rule` adds hidden riders at."""
        if rule.source is None:
            return None, None
        found = (self.served if rule.source == "served" else self.seen).get(key)
        if found is None:
            return None, None
        return (
            None if found.pickups is None else found.pickups * rule.scale,
            None if found.returns is None else found.returns * rule.scale,
        )


@dataclasses.dataclass(frozen=True)
class World:
    """Everything read from the database for one label."""

    hours: dict[tuple[int, datetime.datetime], StationHour]
    calendar: dict[datetime.datetime, readers.CalendarHour]
    usuals: dict[datetime.datetime, Usuals]


@dataclasses.dataclass(frozen=True)
class Decided:
    """One saved decision with code's proposal beside it."""

    clock: datetime.datetime
    station_id: int
    source: str
    decision: str | None
    on_need_list: bool
    anomaly_fired: bool
    code: Move
    agent: Move
    reason: str | None

    @property
    def kind(self) -> str:
        """keep, change, or fallback (the agent failed and code's move stands)."""
        return self.decision or "fallback"


async def score_label(
    session_factory: SessionFactory, *, label: str, out_dir: pathlib.Path, stations: Sequence[int]
) -> dict[str, Any]:
    """Score the decisions of every finished hour of replay `label`; write the files; return the summary.

    `stations` are the stations the job ran on: the averages rung and the deadline
    check look at all of them, not only those the agent answered.
    """
    async with session_factory() as session:
        hours = list(
            await session.scalars(
                sqlalchemy.select(tables.AgentHour).where(
                    tables.AgentHour.label == label,
                    tables.AgentHour.run_kind == tables.RunKind.REPLAY,
                    tables.AgentHour.status == tables.HourStatus.OK,
                )
            )
        )
        hour_ids = [hour.hour_id for hour in hours]
        decided = await _decided(session, hour_ids)
        needs = await _listed(session, hour_ids)
        clocks = sorted({hour.clock for hour in hours})
        days = sorted({_paris_day(clock) for clock in clocks})
        moments = sorted({*clocks, *(day_hour_ends(day)[0] - HOUR for day in days)})
        world = await _read_world(session, stations, clocks, days, moments)

    decision_rows = [row for one in decided for row in _decision_rows(label, one, world)]
    averages_by_clock = {clock: _averages_list(clock, stations, world) for clock in clocks}
    averages_rows = [
        row
        for clock, listed in averages_by_clock.items()
        for need in listed
        for row in _averages_rows(label, clock, need, world)
    ]
    day_rows = [
        row
        for day in days
        for station_id in stations
        for row in _whole_day_rows(label, day, station_id, decided, needs, averages_by_clock, world)
    ]
    deadline_rows = [
        row
        for clock in clocks
        for station_id in stations
        for row in _deadline_rows(clock, station_id, decided, needs, averages_by_clock, world)
    ]
    every_rows = [
        row
        for clock in clocks
        for station_id in stations
        for row in _every_rows(label, clock, station_id, decided, needs, averages_by_clock, world)
    ]
    scored = report.Scored(decision_rows, averages_rows, day_rows, deadline_rows, every_rows)
    summary = report.summarise(label, scored, [fill.name for fill in FILLS])
    await asyncio.to_thread(report.write_files, out_dir, summary, scored)
    return summary


async def _decided(
    session: sqlalchemy.ext.asyncio.AsyncSession, hour_ids: Sequence[uuid.UUID]
) -> list[Decided]:
    """The saved decisions of the hours, each with code's proposal when it was on the list."""
    found = await session.execute(
        sqlalchemy.select(tables.StationDecision, tables.Need)
        .outerjoin(
            tables.Need,
            sqlalchemy.and_(
                tables.Need.hour_id == tables.StationDecision.hour_id,
                tables.Need.station_id == tables.StationDecision.station_id,
                tables.Need.status == tables.NeedStatus.LISTED,
            ),
        )
        .where(tables.StationDecision.hour_id.in_(hour_ids))
        .order_by(tables.StationDecision.clock, tables.StationDecision.station_id)
    )
    return [
        Decided(
            clock=made.clock,
            station_id=made.station_id,
            source=made.source,
            decision=made.decision,
            on_need_list=made.on_need_list,
            anomaly_fired=made.anomaly_fired,
            code=_move(made.clock, need.direction, need.bikes_needed, need.deadline_ts)
            if need
            else NO_MOVE,
            agent=_move(made.clock, made.direction, made.bikes_needed, made.deadline_ts),
            reason=made.reason,
        )
        for made, need in found
    ]


async def _listed(
    session: sqlalchemy.ext.asyncio.AsyncSession, hour_ids: Sequence[uuid.UUID]
) -> dict[tuple[datetime.datetime, int], Move]:
    """Code's proposal for every station on the hours' need lists, by (clock, station)."""
    found = await session.scalars(
        sqlalchemy.select(tables.Need).where(
            tables.Need.hour_id.in_(hour_ids), tables.Need.status == tables.NeedStatus.LISTED
        )
    )
    return {
        (need.clock, need.station_id): _move(
            need.clock, need.direction, need.bikes_needed, need.deadline_ts
        )
        for need in found
    }


def _move(
    clock: datetime.datetime,
    direction: str | None,
    bikes: int | None,
    deadline: datetime.datetime | None,
) -> Move:
    """A saved move as the replay plays it: the hour it is made in counts from the clock.

    A saved move with no direction is the agent keeping a proposal of 0 bikes: no move.
    """
    if direction is None:
        return NO_MOVE
    at_hour = 0 if deadline is None else int((deadline - clock) / HOUR)
    if direction not in ("add_bikes", "remove_bikes") or not 0 <= at_hour < STEPS:
        raise ValueError(f"a saved move at {clock} can't be replayed: {direction} at +{at_hour}h")
    return Move(direction, bikes or 0, at_hour)


async def _read_world(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    stations: Sequence[int],
    clocks: Sequence[datetime.datetime],
    days: Sequence[datetime.date],
    moments: Sequence[datetime.datetime],
) -> World:
    """The hourly rows, the calendar and the usual rates every score needs.

    Usual rates are read as of each clock (and each day's start, for the whole
    day): only hours stamped at or before it, so a score never changes later.
    """
    ends = {clock + step * HOUR for clock in clocks for step in range(STEPS + 1)}
    for day in days:
        day_ends = day_hour_ends(day)
        ends |= {*day_ends, day_ends[0] - HOUR}
    rows = await readers.real_hours(session, stations, sorted(ends))
    calendar = await readers.calendar_hours(session, sorted(ends))
    usuals = {
        moment: Usuals(
            served=await readers.served_rates(session, stations, moment),
            seen=await readers.usual_hours(session, stations, moment),
        )
        for moment in moments
    }
    return World(hours=rows, calendar=calendar, usuals=usuals)


def _paris_day(clock: datetime.datetime) -> datetime.date:
    """The Paris day the hour starting at `clock` belongs to."""
    return clock.astimezone(PARIS).date()


def day_hour_ends(day: datetime.date) -> list[datetime.datetime]:
    """The ends (UTC) of the hours of one Paris day, 00:00 to 24:00 Paris time."""
    start = datetime.datetime.combine(day, datetime.time(), PARIS).astimezone(datetime.UTC)
    end = datetime.datetime.combine(
        day + datetime.timedelta(days=1), datetime.time(), PARIS
    ).astimezone(datetime.UTC)
    return [start + step * HOUR for step in range(1, int((end - start) / HOUR) + 1)]


def _period(day: datetime.date) -> str:
    """dev for the development days, held_out for 12 to 18 Dec, after for later days."""
    if day < HELD_OUT[0]:
        return "dev"
    return "held_out" if day <= HELD_OUT[1] else "after"


def _problem(row: StationHour | None) -> str | None:
    """Why an hour's riders can't be trusted, or None. A dead station's hour is fine: it has none."""
    if row is None:
        return "missing_hour"
    if row.is_dead:
        return None
    if row.flow_marks != readers.FLOW_MARKS_IN_AN_HOUR:
        return "missing_flows"
    if row.marks_out_of_service:
        return "out_of_service"
    return None


def _riders(
    station_id: int, ends: Sequence[datetime.datetime], usuals: Usuals, rule: FillRule, world: World
) -> list[HourRiders]:
    """The real riders of `station_id` in the hours ending at `ends`: counted plus hidden.

    A dead station's riders aren't counted (spec): its hours have none.
    """
    found = []
    for end in ends:
        row = world.hours[station_id, end]
        if row.is_dead:
            found.append(HourRiders(0.0, 0.0))
            continue
        day = world.calendar[end]
        pickups, returns = usuals.rate(rule, (station_id, day.paris_hour, day.working_day))
        found.append(
            hour_riders(
                row.pickups or 0,
                row.returns or 0,
                row.readings_empty,
                row.readings_full,
                pickups,
                returns,
            )
        )
    return found


def _start(station_id: int, at: datetime.datetime, world: World) -> tuple[int, int] | None:
    """The real bike count and working size (bikes plus free docks) at `at`, or None."""
    row = world.hours.get((station_id, at))
    if row is None or row.bikes is None or row.docks is None:
        return None
    return row.bikes, row.bikes + row.docks


def _not_scored(station_id: int, clock: datetime.datetime, world: World) -> str | None:
    """Why a station-hour can't be scored, or None."""
    if _start(station_id, clock, world) is None:
        return "no_reading"
    for step in range(1, STEPS + 1):
        problem = _problem(world.hours.get((station_id, clock + step * HOUR)))
        if problem:
            return problem
    return None


def _describe(move: Move) -> str:
    """A move as one short phrase, such as `remove_bikes 4 at +0h`."""
    if move.direction is None:
        return "no move"
    return f"{move.direction} {move.bikes} at +{move.at_hour}h"


def _truck(station_id: int, ends: Iterable[datetime.datetime], world: World) -> tuple[int, int]:
    """Bikes the operator's vans brought in and took out over the hours ending at `ends`."""
    rows = [world.hours.get((station_id, end)) for end in ends]
    return (
        sum(row.truck_in or 0 for row in rows if row),
        sum(row.truck_out or 0 for row in rows if row),
    )


def _truck_helped(direction: str | None, trucks: tuple[int, int]) -> bool:
    """Whether a real van moved bikes the way `direction` asked."""
    return (direction == "add_bikes" and trucks[0] > 0) or (
        direction == "remove_bikes" and trucks[1] > 0
    )


def _decision_rows(label: str, one: Decided, world: World) -> list[Row]:
    """One row per estimate and rung for one decision."""
    day = _paris_day(one.clock)
    ends = [one.clock + step * HOUR for step in range(1, STEPS + 1)]
    why = _not_scored(one.station_id, one.clock, world)
    flag = one.code.direction or one.agent.direction
    common = {
        "label": label,
        "clock": one.clock.isoformat(),
        "paris_date": day.isoformat(),
        "period": _period(day),
        "station_id": one.station_id,
        "source": one.source,
        "decision": one.kind,
        "on_need_list": one.on_need_list,
        "anomaly_fired": one.anomaly_fired,
        "code_move": _describe(one.code),
        "agent_move": _describe(one.agent),
        "direction_flip": bool(
            one.code.direction and one.agent.direction and one.code.direction != one.agent.direction
        ),
        "changed_bikes": one.code.bikes != one.agent.bikes,
        "changed_deadline": one.code.direction is not None
        and one.agent.direction is not None
        and one.code.at_hour != one.agent.at_hour,
        "truck_helped": _truck_helped(flag, _truck(one.station_id, ends, world)),
        "cites_tool": bool(one.reason and _CITATION.search(one.reason)),
        "scored": why is None,
        "why_not_scored": why or "",
    }
    rows = []
    for rule in FILLS:
        if why is not None:
            rows += [
                common | {"fill": rule.name, "rung": rung, "move": "", "turned_away": ""}
                for rung in RUNGS
            ]
            continue
        start, docks = _start(one.station_id, one.clock, world) or (0, 0)
        riders = _riders(one.station_id, ends, world.usuals[one.clock], rule, world)
        seen = _riders(one.station_id, ends, world.usuals[one.clock], FILLS[-1], world)
        moves = {
            "no_move": NO_MOVE,
            "code": one.code,
            "agent": one.agent,
            "hindsight": rungs.hindsight(start, docks, riders),
        }
        before = play(start, docks, riders, NO_MOVE).total
        for rung, move in moves.items():
            lost = play(start, docks, riders, move)
            rows.append(
                common
                | {
                    "fill": rule.name,
                    "rung": rung,
                    "start": start,
                    "docks": docks,
                    "hidden_pickups": round(
                        sum(r.pickups for r in riders) - sum(r.pickups for r in seen), 3
                    ),
                    "hidden_returns": round(
                        sum(r.returns for r in riders) - sum(r.returns for r in seen), 3
                    ),
                    "move": _describe(move),
                    **_lost(lost),
                    "riders_saved": round(before - lost.total, 6),
                }
            )
    return rows


def _lost(lost: TurnedAway) -> Row:
    """A replay's result as row fields."""
    return {
        "turned_away": round(lost.total, 6),
        "no_bike": round(lost.no_bike, 6),
        "no_dock": round(lost.no_dock, 6),
    }


def _usual_riders(
    station_id: int, clock: datetime.datetime, world: World
) -> list[HourRiders] | None:
    """The averages forecast of the 3 hours after `clock`, or None if any value is missing."""
    found = []
    for step in range(1, STEPS + 1):
        day = world.calendar.get(clock + step * HOUR)
        usual = (
            world.usuals[clock].seen.get((station_id, day.paris_hour, day.working_day))
            if day
            else None
        )
        if usual is None or usual.pickups is None or usual.returns is None:
            return None
        found.append(HourRiders(usual.pickups, usual.returns))
    return found


def _averages_list(
    clock: datetime.datetime, stations: Sequence[int], world: World
) -> list[rungs.AveragesNeed]:
    """The averages rung's need list at `clock`, as long as the job's own list."""
    found = []
    for station_id in stations:
        start = _start(station_id, clock, world)
        if start is None:
            continue
        need = rungs.averages_need(
            station_id,
            bikes=start[0],
            docks=start[1],
            usual=_usual_riders(station_id, clock, world),
        )
        if need is not None:
            found.append(need)
    return rungs.averages_list(found, length=job_settings().need_list.length)


def _averages_rows(
    label: str, clock: datetime.datetime, need: rungs.AveragesNeed, world: World
) -> list[Row]:
    """One row per estimate for one station on the averages list."""
    day = _paris_day(clock)
    why = _not_scored(need.station_id, clock, world)
    ends = [clock + step * HOUR for step in range(1, STEPS + 1)]
    common = {
        "label": label,
        "clock": clock.isoformat(),
        "paris_date": day.isoformat(),
        "period": _period(day),
        "station_id": need.station_id,
        "move": _describe(need.move),
        "riders_expected": round(need.riders_expected, 3),
        "scored": why is None,
        "why_not_scored": why or "",
    }
    rows = []
    for rule in FILLS:
        if why is not None:
            rows.append(common | {"fill": rule.name})
            continue
        start, docks = _start(need.station_id, clock, world) or (0, 0)
        riders = _riders(need.station_id, ends, world.usuals[clock], rule, world)
        before = play(start, docks, riders, NO_MOVE).total
        after = play(start, docks, riders, need.move).total
        rows.append(
            common
            | {
                "fill": rule.name,
                "no_move": round(before, 6),
                "turned_away": round(after, 6),
                "riders_saved": round(before - after, 6),
            }
        )
    return rows


def _every_rows(
    label: str,
    clock: datetime.datetime,
    station_id: int,
    decided: Sequence[Decided],
    needs: Mapping[tuple[datetime.datetime, int], Move],
    averages: Mapping[datetime.datetime, Sequence[rungs.AveragesNeed]],
    world: World,
) -> list[Row]:
    """One row per estimate for one station of the job at one clock, every rung played.

    The fair comparison across rungs whose lists differ: a station a rung didn't pick
    (or the agent didn't answer) gets no move from that rung.
    """
    agent = next(
        (one.agent for one in decided if one.clock == clock and one.station_id == station_id),
        NO_MOVE,
    )
    moves = {
        "no_move": NO_MOVE,
        "code": needs.get((clock, station_id), NO_MOVE),
        "agent": agent,
        "averages": next(
            (need.move for need in averages.get(clock, ()) if need.station_id == station_id),
            NO_MOVE,
        ),
    }
    day = _paris_day(clock)
    why = _not_scored(station_id, clock, world)
    common: Row = {
        "label": label,
        "clock": clock.isoformat(),
        "paris_date": day.isoformat(),
        "period": _period(day),
        "station_id": station_id,
        **{f"{rung}_move": _describe(move) for rung, move in moves.items() if rung != "no_move"},
        "scored": why is None,
        "why_not_scored": why or "",
    }
    if why is not None:
        return [common | {"fill": rule.name} for rule in FILLS]
    start, docks = _start(station_id, clock, world) or (0, 0)
    ends = [clock + step * HOUR for step in range(1, STEPS + 1)]
    rows = []
    for rule in FILLS:
        riders = _riders(station_id, ends, world.usuals[clock], rule, world)
        rows.append(
            common
            | {"fill": rule.name}
            | {
                rung: round(play(start, docks, riders, move).total, 6)
                for rung, move in moves.items()
            }
        )
    return rows


def _whole_day_rows(
    label: str,
    day: datetime.date,
    station_id: int,
    decided: Sequence[Decided],
    needs: Mapping[tuple[datetime.datetime, int], Move],
    averages: Mapping[datetime.datetime, Sequence[rungs.AveragesNeed]],
    world: World,
) -> list[Row]:
    """One row per estimate for one station's whole Paris day, carrying the count from hour to hour.

    Each rung's moves of the day are applied in clock order, at their deadline's
    hour, but a move is applied only if none was applied at the station in the
    `GAP_HOURS` clocks before its own. A move of 0 bikes is never applied.
    """
    ends = day_hour_ends(day)
    day_start = ends[0] - HOUR
    start = _start(station_id, day_start, world)
    problems = [_problem(world.hours.get((station_id, end))) for end in ends]
    why = "no_reading" if start is None else next((p for p in problems if p), None)
    in_day = lambda clock: _paris_day(clock) == day
    proposals = {
        "no_move": [],
        "code": [
            (clock, move)
            for (clock, sid), move in needs.items()
            if sid == station_id and in_day(clock)
        ],
        "agent": [
            (one.clock, one.agent)
            for one in decided
            if one.station_id == station_id and in_day(one.clock)
        ],
        "averages": [
            (clock, need.move)
            for clock, listed in averages.items()
            if in_day(clock)
            for need in listed
            if need.station_id == station_id
        ],
    }
    common = {
        "label": label,
        "paris_date": day.isoformat(),
        "period": _period(day),
        "station_id": station_id,
        "scored": why is None,
        "why_not_scored": why or "",
    }
    if why is not None or start is None:
        return [common | {"fill": rule.name} for rule in FILLS]
    rows = []
    for rule in FILLS:
        riders = _riders(station_id, ends, world.usuals[day_start], rule, world)
        row: Row = common | {"fill": rule.name}
        for rung, moves in proposals.items():
            applied = _applied(moves)
            shifted = [
                dataclasses.replace(move, at_hour=int((clock - day_start) / HOUR) + move.at_hour)
                for clock, move in applied
            ]
            row[rung] = round(play(start[0], start[1], riders, *shifted).total, 6)
            row[f"{rung}_moves"] = len(applied)
        rows.append(row)
    return rows


def _applied(
    moves: Sequence[tuple[datetime.datetime, Move]],
) -> list[tuple[datetime.datetime, Move]]:
    """The moves applied in a whole day: real moves with no applied move in the clocks just before."""
    applied: list[tuple[datetime.datetime, Move]] = []
    for clock, move in sorted(moves, key=lambda pair: pair[0]):
        if move.direction is None or move.bikes == 0:
            continue
        if any(clock - GAP_HOURS * HOUR <= earlier < clock for earlier, _ in applied):
            continue
        applied.append((clock, move))
    return applied


def _deadline_rows(
    clock: datetime.datetime,
    station_id: int,
    decided: Sequence[Decided],
    needs: Mapping[tuple[datetime.datetime, int], Move],
    averages: Mapping[datetime.datetime, Sequence[rungs.AveragesNeed]],
    world: World,
) -> list[Row]:
    """Real trouble and flags for one station and clock, one row per rung.

    Real trouble (the spec's): a station not full at the clock whose real count is
    full at the end of step 1, 2 or 3; the same for empty. It is caught in time when
    the rung flagged the station in the matching direction (remove bikes for full)
    with a deadline at or before the start of that hour. A flag "saw trouble" when
    the real count reached its side at any of the 3 hour ends, even if it was there
    already at the clock; one that didn't is a false flag, unless a van moved bikes
    the way it asked inside the 3 hours.
    """
    now = world.hours.get((station_id, clock))
    if now is None or now.bikes is None or now.docks is None:
        return []
    day = _paris_day(clock)
    after = [world.hours.get((station_id, clock + step * HOUR)) for step in range(1, STEPS + 1)]
    full_at = next((s for s, row in enumerate(after) if row and row.docks == 0), None)
    empty_at = next((s for s, row in enumerate(after) if row and row.bikes == 0), None)
    trouble = {
        side: at
        for side, at, already in (
            ("remove_bikes", full_at, now.docks == 0),
            ("add_bikes", empty_at, now.bikes == 0),
        )
        if at is not None and not already
    }
    agent = next(
        (one for one in decided if one.clock == clock and one.station_id == station_id), None
    )
    flags = {
        "code": needs.get((clock, station_id)),
        # A keep of a 0-bike proposal saves no direction; its flag is still code's.
        "agent": (agent.agent if agent.agent.direction else needs.get((clock, station_id)))
        if agent
        else None,
        "averages": next(
            (need.move for need in averages.get(clock, ()) if need.station_id == station_id), None
        ),
    }
    trucks = _truck(station_id, [clock + step * HOUR for step in range(1, STEPS + 1)], world)
    rows = []
    for rung, flag in flags.items():
        row: Row = {
            "rung": rung,
            "period": _period(day),
            "trouble": len(trouble),
            "caught_in_time": sum(
                1
                for side, at in trouble.items()
                if flag and flag.direction == side and flag.at_hour <= at
            ),
            "flags": int(flag is not None),
            "flags_saw_trouble": 0,
            "flags_truck": 0,
            "flags_false": 0,
        }
        if flag is not None:
            reached = full_at if flag.direction == "remove_bikes" else empty_at
            if reached is not None:
                row["flags_saw_trouble"] = 1
            elif _truck_helped(flag.direction, trucks):
                row["flags_truck"] = 1
            else:
                row["flags_false"] = 1
        rows.append(row)
    return rows
