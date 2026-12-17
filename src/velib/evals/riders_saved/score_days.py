"""Replay whole Paris days with the agent's moves and with none, for a replay label; write the files.

Each day is played from 00:00 to 24:00 Paris time, carrying the count from hour to
hour, two ways: with no move, and with the agent's moves applied at their deadline's
hour. No decision gets a
score of its own. Riders saved count from no
move. Riders play in 15-minute slices (the main step) and in hours; hidden riders
(the minutes a station sat empty or full) are estimated in five ways at each step,
ten in all, so each result shows how much it leans on them.

Reads only. Writes four files to the folder given: `whole_day.csv` (one row per
station, day and estimate), `day_hours.csv` (one row per station and hour, main
estimate), `summary.json` and `report.md`.
"""

import asyncio
import collections
import dataclasses
import datetime
import pathlib
import uuid
import zoneinfo
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, Literal

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent import tables
from velib.agent.job.choose_stations.riders_turned_away import STEPS
from velib.agent.job.gather_facts import history
from velib.evals.riders_saved import report
from velib.evals.riders_saved.replay_riders import (
    NO_MOVE,
    HourRiders,
    Move,
    hour_riders,
    play_slices,
)
from velib.shared.database_tables import Flow, StationHour, StationStatus

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Usual = Mapping[tuple[int, int, bool], history.UsualHour]
type Row = dict[str, Any]

HOUR: Final = datetime.timedelta(hours=1)
PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
HELD_OUT: Final = (datetime.date(2026, 12, 12), datetime.date(2026, 12, 18))
# Labels whose hours must never be scored, with why.
NEVER_SCORED: Final = {
    "built-examples": (
        "its hours ran on a copy of the data with a planted fault, so the real riders "
        "don't match what the agent saw"
    ),
}
# A move is applied only if none was applied at the station this long before.
GAP_HOURS: Final = 2


QUARTER: Final = datetime.timedelta(minutes=15)
QUARTERS_IN_AN_HOUR: Final = 4

type Step = Literal["15min", "hourly"]


@dataclasses.dataclass(frozen=True)
class FillRule:
    """One way to replay real riders: the step riders are played in, and the hidden-rider estimate.

    `step` is the slice riders are netted in: `15min` plays the four quarter-hour rows
    of each hour (`flows_15min`, `station_status_15min`), `hourly` the hour's row of
    `station_hourly`. Within a slice, returns and pick-ups cancel first.

    `source` is the usual rate the hidden riders come from: `served` is riders per
    minute the station could serve them (`history.served_rates`), `seen` the mean of
    the hours in which demand was seen (`history.usual_hours`).
    None adds no hidden riders at all: the count of riders seen, a floor. `scale`
    multiplies the rate, to show how much a result leans on it.
    """

    name: str
    source: Literal["served", "seen"] | None
    scale: float
    step: Step

    @property
    def per_hour(self) -> int:
        """Slices in an hour."""
        return QUARTERS_IN_AN_HOUR if self.step == "15min" else 1


_ESTIMATES: Final = (
    ("served_rate", "served", 1.0),
    ("served_rate_x0.5", "served", 0.5),
    ("served_rate_x1.5", "served", 1.5),
    ("seen_hours", "seen", 1.0),
    ("none", None, 0.0),
)
# The 15-minute replay is the main version; hourly netting is played beside it.
FILLS: Final = tuple(
    FillRule(name, source, scale, "15min") for name, source, scale in _ESTIMATES
) + tuple(FillRule(f"hourly_{name}", source, scale, "hourly") for name, source, scale in _ESTIMATES)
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
    """Everything read from the database for one label: hourly and 15-minute rows, by (station, end).

    `usuals` holds the usual rates as of each day's start, by that moment.
    """

    hours: dict[tuple[int, datetime.datetime], StationHour]
    flows: dict[tuple[int, datetime.datetime], Flow]
    status: dict[tuple[int, datetime.datetime], StationStatus]
    calendar: dict[datetime.datetime, history.CalendarHour]
    usuals: dict[datetime.datetime, Usuals]


@dataclasses.dataclass(frozen=True)
class Decided:
    """One saved decision: the agent's move at a station and clock (none, when its run failed)."""

    clock: datetime.datetime
    station_id: int
    agent: Move


async def score_label(
    session_factory: SessionFactory, *, label: str, out_dir: pathlib.Path, stations: Sequence[int]
) -> dict[str, Any]:
    """Replay the days of every finished hour of replay `label`; write the files; return the summary.

    `stations` are the stations the job ran on: every one is replayed, not only those
    the agent answered. A label in `NEVER_SCORED` is refused.
    """
    if label in NEVER_SCORED:
        raise ValueError(f"label {label} is never scored: {NEVER_SCORED[label]}")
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
        if not hours:
            raise ValueError(f"no finished replay hours for label {label}")
        hour_ids = [hour.hour_id for hour in hours]
        decided = await _decided(session, hour_ids)
    clocks = sorted({hour.clock for hour in hours})
    return await _score(session_factory, label, decided, clocks, stations, out_dir)


@dataclasses.dataclass(frozen=True)
class RunSetScores:
    """One run set's whole-day replay: hour rows (main estimate), whole days, and hours run.

    `days` holds the `whole_day.csv` rows of the days whose last hour is built and final
    (every estimate). `hours_run` gives, by Paris date, how many hours the set ran.
    """

    hours: list[Row]
    days: list[Row]
    hours_run: dict[str, int]


NO_SCORES: Final = RunSetScores([], [], {})


async def score_run_set(
    session_factory: SessionFactory,
    *,
    run_kind: str,
    label: str | None,
    stations: Sequence[int],
    with_live: bool = False,
) -> RunSetScores:
    """Replay the days of one run set (live has no label); give its hour rows and whole days.

    `with_live` joins the live set's finished hours on the set's own Paris days into one
    replay of each day: both sets' moves play in one world, and where both decided at the
    same station and clock, the live decision is the one played. `hours_run` counts both.
    The writer sets it for a past set alone (`velib.shared.run_sets`), so its day scores whole.

    The rows are the whole-day replay's hour rows (as `day_hours.csv`), for every
    station of every Paris day the set has a clock on. Every finished hour of the set
    is read, whatever its label: a set the files command refuses (`NEVER_SCORED`) is
    still scored here against the database it ran on. The set's own stations are
    replayed even if `stations` leaves one out. Nothing is given before its hour is
    built. The collector rebuilds the newest hour once more (a raw file can land
    late), so a row for the newest hour can change once: the next write replaces it,
    and an hour is final once a later one is built. An hour unfit at its first build
    (`_unfit`) gives nothing until it is final or rebuilt fit: no row for it while any
    station's copy is unfit, so a page never shows a running total over a skipped hour
    that the rebuild then fills. A whole day is given by the same rule, by its last hour.
    """
    async with session_factory() as session:
        hours = list(
            await session.scalars(
                sqlalchemy.select(tables.AgentHour).where(
                    tables.AgentHour.run_kind == run_kind,
                    tables.AgentHour.label.is_not_distinct_from(label),
                    tables.AgentHour.status == tables.HourStatus.OK,
                )
            )
        )
        if not hours:
            return NO_SCORES
        days = sorted({_paris_day(hour.clock) for hour in hours})
        if with_live:
            live = await session.scalars(
                sqlalchemy.select(tables.AgentHour).where(
                    tables.AgentHour.run_kind == tables.RunKind.LIVE,
                    tables.AgentHour.label.is_(None),
                    tables.AgentHour.status == tables.HourStatus.OK,
                )
            )
            # Only the set's own days are replayed, so other days' live decisions would
            # never play: leaving them out keeps the read to those days.
            live_hours = [hour for hour in live if _paris_day(hour.clock) in days]
        else:
            live_hours = []
        decided = _live_wins(
            await _decided(session, [hour.hour_id for hour in hours]),
            await _decided(session, [hour.hour_id for hour in live_hours]),
        )
        newest = await session.scalar(sqlalchemy.select(sqlalchemy.func.max(StationHour.ts)))
    if newest is None:
        return NO_SCORES
    stations = sorted({*stations, *(one.station_id for one in decided)})
    clocks = sorted({hour.clock for hour in [*hours, *live_hours]})
    async with session_factory() as session:
        world = await _read_world(session, stations, days)
    day_rows, rows = await asyncio.to_thread(
        _run_set_rows, label or run_kind, decided, days, stations, world
    )
    unfit = any(_unfit(station_id, newest, world) for station_id in stations)
    final = lambda end: end < newest or (end == newest and not unfit)
    hours_run = collections.Counter(_paris_day(clock).isoformat() for clock in clocks)
    return RunSetScores(
        hours=[row for row in rows if final(datetime.datetime.fromisoformat(row["clock"]) + HOUR)],
        days=[
            row
            for row in day_rows
            if final(day_hour_ends(datetime.date.fromisoformat(row["paris_date"]))[-1])
        ],
        hours_run=dict(hours_run),
    )


def _live_wins(replayed: Sequence[Decided], live: Sequence[Decided]) -> list[Decided]:
    """The replay's decisions and the live ones together; live wins a station and clock."""
    taken = {(one.station_id, one.clock) for one in live}
    return [
        *(one for one in replayed if (one.station_id, one.clock) not in taken),
        *live,
    ]


def _unfit(station_id: int, end: datetime.datetime, world: World) -> bool:
    """Whether the station's rows for the hour ending at `end` can't be played (main estimate).

    Only the rows the collector builds count: the calendar is never rebuilt, so an
    hour it lacks is already final. The answer only matters when some row ends at
    `end`, and then the hour's rows were read into `world`; for any other hour a
    station can read as unfit, which holds nothing.
    """
    return isinstance(_slices(station_id, end, FILLS[0], world), str)


def _run_set_rows(
    label: str,
    decided: Sequence[Decided],
    days: Sequence[datetime.date],
    stations: Sequence[int],
    world: World,
) -> tuple[list[Row], list[Row]]:
    """Every station's whole days (every estimate) and day hours (main estimate)."""
    day_rows, hour_rows = [], []
    for day in days:
        for station_id in stations:
            whole, hourly = _whole_day_rows(label, day, station_id, decided, world)
            day_rows += whole
            hour_rows += hourly
    return day_rows, hour_rows


async def _score(
    session_factory: SessionFactory,
    label: str,
    decided: Sequence[Decided],
    clocks: Sequence[datetime.datetime],
    stations: Sequence[int],
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """Replay the days of `clocks` with each side's moves; write the files; return the summary."""
    if not clocks:
        raise ValueError(f"{label}: no clock to score")
    days = sorted({_paris_day(clock) for clock in clocks})
    async with session_factory() as session:
        world = await _read_world(session, stations, days)
    # Every replay is CPU work: it runs off the event loop.
    return await asyncio.to_thread(_score_world, label, decided, days, stations, world, out_dir)


def _score_world(
    label: str,
    decided: Sequence[Decided],
    days: Sequence[datetime.date],
    stations: Sequence[int],
    world: World,
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """Replay every day on what `world` holds, then write the files and return the summary."""
    day_rows, hour_rows = [], []
    for day in days:
        for station_id in stations:
            whole, hourly = _whole_day_rows(label, day, station_id, decided, world)
            day_rows += whole
            hour_rows += hourly
    scored = report.Scored(day_rows, hour_rows)
    summary = report.summarise(label, scored, [fill.name for fill in FILLS])
    report.write_files(out_dir, summary, scored)
    return summary


async def _decided(
    session: sqlalchemy.ext.asyncio.AsyncSession, hour_ids: Sequence[uuid.UUID]
) -> list[Decided]:
    """The agent's saved move at each station and clock of the hours.

    A failed run is no move, whatever its row holds: until 17 December 2026 it held the
    calculation's move, which the agent never chose.
    """
    found = await session.scalars(
        sqlalchemy.select(tables.StationDecision)
        .where(tables.StationDecision.hour_id.in_(hour_ids))
        .order_by(tables.StationDecision.clock, tables.StationDecision.station_id)
    )
    return [
        Decided(
            clock=made.clock,
            station_id=made.station_id,
            agent=NO_MOVE
            if made.source == tables.DecisionSource.FAILED
            else _move(made.clock, made.direction, made.bikes_needed, made.deadline_ts),
        )
        for made in found
    ]


def _move(
    clock: datetime.datetime,
    direction: str | None,
    bikes: int | None,
    deadline: datetime.datetime | None,
) -> Move:
    """A saved move as the replay plays it: the hour it is made in counts from the clock.

    A saved move of 0 bikes, or with no direction, is no move. The job saves a 0-bike
    need with no deadline (NULL), which means "no deadline", never "now".
    """
    if direction is None or not bikes:
        return NO_MOVE
    at_hour = 0 if deadline is None else int((deadline - clock) / HOUR)
    if direction not in ("add_bikes", "remove_bikes") or not 0 <= at_hour < STEPS:
        raise ValueError(f"a saved move at {clock} can't be replayed: {direction} at +{at_hour}h")
    return Move(direction, bikes or 0, at_hour)


async def _read_world(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    stations: Sequence[int],
    days: Sequence[datetime.date],
) -> World:
    """The hourly and 15-minute rows, the calendar and the usual rates the days' replay needs.

    Each day's hours and the hour before its start, whose count the replay starts from.
    Usual rates are read as of each day's start: only hours stamped at or before it, so
    a score never changes later.
    """
    ends: set[datetime.datetime] = set()
    starts = []
    for day in days:
        day_ends = day_hour_ends(day)
        ends |= {*day_ends, day_ends[0] - HOUR}
        starts.append(day_ends[0] - HOUR)
    rows = await history.real_hours(session, stations, sorted(ends))
    calendar = await history.calendar_hours(session, sorted(ends))
    window = (
        sqlalchemy.and_(Flow.ts > min(ends) - HOUR, Flow.ts <= max(ends)),
        sqlalchemy.and_(StationStatus.ts > min(ends) - HOUR, StationStatus.ts <= max(ends)),
    )
    flows = {
        (row.station_id, row.ts): row
        for row in await session.scalars(
            sqlalchemy.select(Flow).where(Flow.station_id.in_(stations), window[0])
        )
    }
    status = {
        (row.station_id, row.ts): row
        for row in await session.scalars(
            sqlalchemy.select(StationStatus).where(
                StationStatus.station_id.in_(stations), window[1]
            )
        )
    }
    usuals = {
        moment: Usuals(
            served=await history.served_rates(session, stations, moment),
            seen=await history.usual_hours(session, stations, moment),
        )
        for moment in starts
    }
    return World(hours=rows, flows=flows, status=status, calendar=calendar, usuals=usuals)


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
    if row.flow_marks != history.FLOW_MARKS_IN_AN_HOUR:
        return "missing_flows"
    if row.marks_out_of_service:
        return "out_of_service"
    return None


def _slices(
    station_id: int, end: datetime.datetime, rule: FillRule, world: World
) -> list[tuple[int, int, int, int]] | str | None:
    """The counted riders and minutes empty and full of each slice of the hour.

    Each slice of the hour ending at `end` is (pick-ups, returns, minutes empty,
    minutes full). Returns why the hour can't be trusted instead, or None for a dead station's hour, which has no
    riders (a dead station's riders aren't counted). An hour or quarter-hour
    with a missing row, missing flows, or a closed station can't be trusted.

    Dead is read per step: hourly play uses the hour row's flag; 15-minute play
    makes the whole hour dead when any of its quarters is, so riders counted in its
    other quarters are dropped too. A station that dies mid-hour is rare and its
    counts around that time are not to be trusted.
    """
    if rule.step == "hourly":
        row = world.hours.get((station_id, end))
        problem = _problem(row)
        if problem or row is None or row.is_dead:
            return problem
        return [(row.pickups or 0, row.returns or 0, row.readings_empty, row.readings_full)]
    found = []
    for quarter in range(QUARTERS_IN_AN_HOUR - 1, -1, -1):
        mark = end - quarter * QUARTER
        status, flow = world.status.get((station_id, mark)), world.flows.get((station_id, mark))
        if status is None:
            return "missing_status"
        if status.is_dead:
            return None
        if not (status.is_installed and status.is_renting and status.is_returning):
            return "out_of_service"
        if flow is None:
            return "missing_flows"
        found.append((flow.pickups, flow.returns, status.readings_empty, status.readings_full))
    return found


def _hour_slices(
    station_id: int, end: datetime.datetime, usuals: Usuals, rule: FillRule, world: World
) -> list[HourRiders] | str:
    """The riders of each slice of the hour ending at `end`, hidden ones included, or why not.

    Hidden riders: per slice, the usual rate per hour over 60 times the minutes the
    station sat empty (pick-ups) or full (returns), at the rate for the hour's Paris
    clock hour. A dead station's hour has no riders.
    """
    slices = _slices(station_id, end, rule, world)
    if isinstance(slices, str):
        return slices
    if slices is None:
        return [HourRiders(0.0, 0.0)] * rule.per_hour
    day = world.calendar.get(end)
    if day is None:
        return "missing_calendar"
    rate = usuals.rate(rule, (station_id, day.paris_hour, day.working_day))
    return [
        hour_riders(pickups, returns, empty, full, *rate)
        for pickups, returns, empty, full in slices
    ]


@dataclasses.dataclass(frozen=True)
class DayPlay:
    """One station's Paris day, replayed hour by hour with each side's applied moves.

    `hours` holds, for each hour of the day in order, the riders each side turned away
    in it, or why the hour was left out. `applied` is each side's applied moves.
    """

    hours: list[dict[str, float] | str]
    applied: dict[str, list[tuple[datetime.datetime, Move]]]


def _day_play(
    station_id: int,
    day: datetime.date,
    sides: Mapping[str, Sequence[tuple[datetime.datetime, Move]]],
    rule: FillRule,
    world: World,
) -> DayPlay:
    """Replay one station's day for both sides, skipping each hour that can't be scored.

    An hour left out is skipped: no move is applied in it and its riders aren't
    played. The station's replay then starts again at the next good hour from its
    real count, so the riders turned away up to any hour never change once that hour
    is scored. Each side's moves are applied at their deadline's hour by `_applied`,
    over the hours that can be scored. Usual rates are those known at the day's start.
    """
    ends = day_hour_ends(day)
    day_start = ends[0] - HOUR
    usuals = world.usuals[day_start]
    found: list[list[HourRiders] | str] = []
    for end in ends:
        slices = _hour_slices(station_id, end, usuals, rule, world)
        found.append(slices)
    # Runs of good hours, each from a real count at its start: (first hour, last hour, count).
    runs: list[list[Any]] = []
    for index, slices in enumerate(found):
        if isinstance(slices, str):
            continue
        if runs and runs[-1][1] == index - 1:
            runs[-1][1] = index
            continue
        start = _start(station_id, ends[index] - HOUR, world)
        if start is None:  # no count to restart from: this hour is left out too
            found[index] = "no_reading"
            continue
        runs.append([index, index, start])
    good = {index for index, slices in enumerate(found) if not isinstance(slices, str)}
    hour_of = lambda clock, move: int((clock - day_start) / HOUR) + move.at_hour
    applied = {
        side: _applied(
            [(clock, move) for clock, move in moves if hour_of(clock, move) in good], hour_of
        )
        for side, moves in sides.items()
    }
    played: dict[int, dict[str, float]] = collections.defaultdict(dict)
    for first, last, (bikes, docks) in runs:
        riders = [
            one
            for slices in found[first : last + 1]
            if not isinstance(slices, str)
            for one in slices
        ]
        for side, moves in applied.items():
            # A move outside this run falls on no slice of it, so the replay never makes it.
            shifted = [
                dataclasses.replace(move, at_hour=(hour_of(clock, move) - first) * rule.per_hour)
                for clock, move in moves
            ]
            lost = play_slices(bikes, docks, riders, *shifted)
            for offset in range(last - first + 1):
                part = lost[offset * rule.per_hour : (offset + 1) * rule.per_hour]
                played[first + offset][side] = sum(one.total for one in part)
    hours = [
        slices if isinstance(slices, str) else played[index] for index, slices in enumerate(found)
    ]
    return DayPlay(hours, applied)


def _start(station_id: int, at: datetime.datetime, world: World) -> tuple[int, int] | None:
    """The real bike count and working size (bikes plus free docks) at `at`, or None."""
    row = world.hours.get((station_id, at))
    if row is None or row.bikes is None or row.docks is None:
        return None
    return row.bikes, row.bikes + row.docks


def _whole_day_rows(
    label: str,
    day: datetime.date,
    station_id: int,
    decided: Sequence[Decided],
    world: World,
) -> tuple[list[Row], list[Row]]:
    """One row per estimate for one station's whole Paris day, and one row per hour at the main one.

    The day is replayed by `_day_play`: hours that can't be scored are skipped and the
    station restarts from its real count after them, and each side's moves of the day
    are applied in the order they land, at their deadline's hour, by `_applied`: the
    newest advice wins an hour two moves land in, and a move applies only if none was
    applied at the station in the `GAP_HOURS` hours before its own. A move of 0 bikes
    is never applied. The hour rows hold the riders each side turned away in that hour, from
    the same replay, so a running total of them never changes once an hour is scored.
    """
    ends = day_hour_ends(day)
    in_day = lambda clock: _paris_day(clock) == day
    sides = {
        "no_move": [],
        "agent": [
            (one.clock, one.agent)
            for one in decided
            if one.station_id == station_id and in_day(one.clock)
        ],
    }
    common = {
        "label": label,
        "paris_date": day.isoformat(),
        "period": _period(day),
        "station_id": station_id,
    }
    rows, hour_rows = [], []
    for rule in FILLS:
        played = _day_play(station_id, day, sides, rule, world)
        left_out = [why for why in played.hours if isinstance(why, str)]
        good = [hour for hour in played.hours if not isinstance(hour, str)]
        row: Row = common | {
            "fill": rule.name,
            "step": rule.step,
            "scored": bool(good),
            "why_not_scored": "" if good else collections.Counter(left_out).most_common(1)[0][0],
            "unscored_hours": len(left_out),
        }
        for side in sides:
            row[side] = round(sum(hour[side] for hour in good), 6)
            row[f"{side}_moves"] = len(played.applied[side])
        rows.append(row)
        if rule.name != MAIN_FILL:
            continue
        for end, hour in zip(ends, played.hours, strict=True):
            hour_row: Row = common | {"clock": (end - HOUR).isoformat(), "fill": rule.name}
            if isinstance(hour, str):
                hour_rows.append(hour_row | {"scored": False, "why_not_scored": hour})
                continue
            hour_rows.append(
                hour_row
                | {"scored": True, "why_not_scored": ""}
                | {side: round(hour[side], 6) for side in sides}
            )
    return rows, hour_rows


def _applied(
    moves: Sequence[tuple[datetime.datetime, Move]],
    landing: Callable[[datetime.datetime, Move], int],
) -> list[tuple[datetime.datetime, Move]]:
    """The moves applied in a whole day at one station, in the order they land.

    A move lands in its deadline's hour (`landing`). Of the real moves landing in one
    hour, the one advised last is the newest advice and the only one applied. A move is
    applied only if no other was applied in the `GAP_HOURS` hours before its own: a van
    doesn't serve one station twice in 2 hours. Whether a move applies then depends only
    on the hours up to its own, so a running total, once written, never changes.
    """
    newest: dict[int, tuple[datetime.datetime, Move]] = {}
    for clock, move in sorted(moves, key=lambda pair: pair[0]):
        if move.direction is not None and move.bikes > 0:
            newest[landing(clock, move)] = (clock, move)
    applied: list[tuple[datetime.datetime, Move]] = []
    landed: list[int] = []
    for hour in sorted(newest):
        if any(hour - GAP_HOURS <= earlier < hour for earlier in landed):
            continue
        applied.append(newest[hour])
        landed.append(hour)
    return applied
