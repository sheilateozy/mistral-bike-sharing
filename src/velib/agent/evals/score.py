"""Replay whole Paris days with every rung's moves, for a replay label or code's own list; write the files.

Each day is played from 00:00 to 24:00 Paris time, carrying the count from hour to
hour, with the moves of each rung applied at their deadline's hour: no move, code's
proposals, the agent's answers, and the averages rung's own list. No decision gets a
score of its own (spec, "How long a move is scored for"). Riders saved count from no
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
import decimal
import pathlib
import uuid
import zoneinfo
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, Literal

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent import readers, tables
from velib.agent.evals import observed, report, rungs, sizing
from velib.agent.evals.replay import (
    NO_MOVE,
    HourRiders,
    Move,
    hour_riders,
    play_slices,
)
from velib.agent.evals.sizing import Rule as Sizing
from velib.agent.job import inputs
from velib.agent.job import needs as job_needs
from velib.agent.job.needs import STEPS
from velib.agent.job.settings import NeedListSettings, job_settings
from velib.models import Flow, StationHour, StationStatus

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Usual = Mapping[tuple[int, int, bool], readers.UsualHour]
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
# A whole-day change is applied only if none was applied at the station this long before.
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
    minute the station could serve them (`readers.served_rates`), `seen` the mean of
    the hours in which demand was seen (`readers.usual_hours`, the averages forecast).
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
# The 15-minute replay is the spec's main version; hourly netting is played beside it.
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
    """Everything read from the database for one label: hourly and 15-minute rows, by (station, end)."""

    hours: dict[tuple[int, datetime.datetime], StationHour]
    flows: dict[tuple[int, datetime.datetime], Flow]
    status: dict[tuple[int, datetime.datetime], StationStatus]
    calendar: dict[datetime.datetime, readers.CalendarHour]
    usuals: dict[datetime.datetime, Usuals]


@dataclasses.dataclass(frozen=True)
class Decided:
    """One saved decision: the agent's move at a station and clock (code's own, when no agent ran)."""

    clock: datetime.datetime
    station_id: int
    agent: Move


async def score_label(
    session_factory: SessionFactory, *, label: str, out_dir: pathlib.Path, stations: Sequence[int]
) -> dict[str, Any]:
    """Replay the days of every finished hour of replay `label`; write the files; return the summary.

    `stations` are the stations the job ran on: every one is replayed and the averages
    rung picks from all of them, not only those the agent answered. A label in
    `NEVER_SCORED` is refused.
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
        needs = await _listed(session, hour_ids)
    clocks = sorted({hour.clock for hour in hours})
    return await _score(session_factory, label, decided, needs, clocks, stations, out_dir, {})


async def score_code_days(
    session_factory: SessionFactory,
    *,
    first_day: datetime.date,
    last_day: datetime.date,
    out_dir: pathlib.Path,
    stations: Sequence[int],
    order: job_needs.Order | None = None,
    sizing: Sizing = "code",
    earlier_cap: int | None = None,
    drop_zero: bool = False,
) -> dict[str, Any]:
    """Score code's own need list at every clock of whole Paris days, from saved Timestral runs.

    No agent: at each clock, code's need list is worked out again by the job's own
    functions (`inputs.forecast_run`, `inputs.station_now`, `needs.work_out`,
    `needs.need_list`) from the saved run made at that clock. Each listed station is
    a decision whose agent answer is code's own, so the agent rung plays code's moves.
    A clock with no saved run is counted, not scored. A clock whose 3 hours run past
    `last_day` is left out, so no later day is read (the averages rung reads the
    usual riders of the 3 hours after each clock). Refuses the held-out week.

    `order` sorts the need list; None means the job's own setting. `sizing` sizes each
    candidate's move by one of `sizing.RULES` (code's direction and deadline kept; the
    order doesn't read the number of bikes). The list is the job's: every need above 0
    bikes, with no cap. `earlier_cap` rebuilds the EARLIER design instead, kept only for
    comparison: the first `earlier_cap` candidates in order, needs of 0 bikes included
    (each is no move); with `drop_zero` too, those are dropped first so the next one
    moves up. Refuses a run that lists nobody.
    """
    if drop_zero and earlier_cap is None:
        raise ValueError("drop_zero goes with earlier_cap: the job's list already drops needs of 0")
    if first_day > last_day:
        raise ValueError(f"the first day {first_day} comes after the last {last_day}")
    if last_day >= HELD_OUT[0]:
        raise ValueError(f"{first_day} to {last_day}: days from {HELD_OUT[0]} on are held out")
    chosen = job_settings().need_list
    days = [first_day + datetime.timedelta(days=n) for n in range((last_day - first_day).days + 1)]
    end = day_hour_ends(last_day)[-1]
    read: list[
        tuple[
            datetime.datetime,
            inputs.RunLevels,
            dict[tuple[int, datetime.datetime], Any],
            dict[int, list[HourRiders] | None],
        ]
    ] = []
    missing, past_the_end = 0, 0
    async with session_factory() as session:
        for clock in (hour_end - HOUR for day in days for hour_end in day_hour_ends(day)):
            if clock + STEPS * HOUR > end:
                past_the_end += 1
                continue
            run = await inputs.forecast_run(session, clock, live_only=False)
            if run is None:
                missing += 1
                continue
            levels = await inputs.forecast_levels(session, run.forecast_run_id, stations)
            rows = await inputs.hourly_rows(session, stations, [clock])
            usual = await usual_ahead(session, stations, clock) if sizing == "usual_floor" else {}
            read.append((clock, levels, rows, usual))
    # Sizing can be CPU-heavy (441 pairs per candidate), so it runs off the event loop.
    listed = await asyncio.to_thread(
        lambda: {
            clock: _code_list(
                [
                    inputs.station_now(station, rows.get((station, clock)), levels)
                    for station in stations
                ],
                chosen,
                order or chosen.order,
                sizing,
                usual,
                earlier_cap=earlier_cap,
                drop_zero=drop_zero,
            )
            for clock, levels, rows, usual in read
        }
    )
    clocks = list(listed)
    needs = {
        (clock, need.station_id): _need_move(need)
        for clock, found in listed.items()
        for need in found
    }
    decided = [Decided(clock, station_id, move) for (clock, station_id), move in needs.items()]
    extra = {"clocks_without_forecast": missing, "clocks_past_the_last_day": past_the_end}
    label = (
        f"code {first_day} to {last_day}, {order or chosen.order} order, {sizing} sizing"
        + (f", earlier design: first {earlier_cap}" if earlier_cap is not None else "")
        + (", needs of 0 bikes dropped" if drop_zero else "")
    )
    if not decided:
        raise ValueError(f"{label}: no decision to score")
    code_lists = {
        clock: [
            observed.Listed(need.station_id, need.direction, need.bikes_needed or 0)
            for need in found
        ]
        for clock, found in listed.items()
    }
    return await _score(
        session_factory, label, decided, needs, clocks, stations, out_dir, extra, code_lists
    )


async def score_run_set(
    session_factory: SessionFactory,
    *,
    run_kind: str,
    label: str | None,
    stations: Sequence[int],
) -> list[Row]:
    """Replay the days of one run set (live has no label); give its hour rows at the main estimate.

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
    that the rebuild then fills.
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
            return []
        hour_ids = [hour.hour_id for hour in hours]
        decided = await _decided(session, hour_ids)
        needs = await _listed(session, hour_ids)
        newest = await session.scalar(sqlalchemy.select(sqlalchemy.func.max(StationHour.ts)))
    if newest is None:
        return []
    stations = sorted({*stations, *(one.station_id for one in decided)})
    clocks = sorted({hour.clock for hour in hours})
    days = sorted({_paris_day(clock) for clock in clocks})
    moments = sorted({*clocks, *(day_hour_ends(day)[0] - HOUR for day in days)})
    async with session_factory() as session:
        world = await _read_world(session, stations, clocks, days, moments)
    rows = await asyncio.to_thread(
        _run_set_hours, label or run_kind, decided, needs, clocks, days, stations, world
    )
    unfit = any(_unfit(station_id, newest, world) for station_id in stations)
    return [
        row
        for row in rows
        if (end := datetime.datetime.fromisoformat(row["clock"]) + HOUR) < newest
        or (end == newest and not unfit)
    ]


def _unfit(station_id: int, end: datetime.datetime, world: World) -> bool:
    """Whether the station's rows for the hour ending at `end` can't be played (main estimate).

    Only the rows the collector builds count: the calendar is never rebuilt, so an
    hour it lacks is already final. The answer only matters when some row ends at
    `end`, and then the hour's rows were read into `world`; for any other hour a
    station can read as unfit, which holds nothing.
    """
    return isinstance(_slices(station_id, end, FILLS[0], world), str)


def _run_set_hours(
    label: str,
    decided: Sequence[Decided],
    needs: Mapping[tuple[datetime.datetime, int], Move],
    clocks: Sequence[datetime.datetime],
    days: Sequence[datetime.date],
    stations: Sequence[int],
    world: World,
) -> list[Row]:
    """Every station's day hours at the main estimate."""
    averages_by_clock = {clock: _averages_list(clock, stations, world) for clock in clocks}
    return [
        row
        for day in days
        for station_id in stations
        for row in _whole_day_rows(
            label, day, station_id, decided, needs, averages_by_clock, world
        )[1]
    ]


async def _score(
    session_factory: SessionFactory,
    label: str,
    decided: Sequence[Decided],
    needs: Mapping[tuple[datetime.datetime, int], Move],
    clocks: Sequence[datetime.datetime],
    stations: Sequence[int],
    out_dir: pathlib.Path,
    extra: Mapping[str, Any],
    code_lists: observed.Lists | None = None,
) -> dict[str, Any]:
    """Replay the days of `clocks` with every rung's moves; write the files; return the summary.

    With `code_lists` (code's need list at each clock, in order), the summary also holds
    the observed-only score of that list and of the averages list.
    """
    if not clocks:
        raise ValueError(f"{label}: no clock to score")
    days = sorted({_paris_day(clock) for clock in clocks})
    moments = sorted({*clocks, *(day_hour_ends(day)[0] - HOUR for day in days)})
    async with session_factory() as session:
        world = await _read_world(session, stations, clocks, days, moments)

    # Every replay is CPU work: it runs off the event loop.
    return await asyncio.to_thread(
        _score_world,
        label,
        decided,
        needs,
        clocks,
        days,
        stations,
        world,
        out_dir,
        extra,
        code_lists,
    )


def _score_world(
    label: str,
    decided: Sequence[Decided],
    needs: Mapping[tuple[datetime.datetime, int], Move],
    clocks: Sequence[datetime.datetime],
    days: Sequence[datetime.date],
    stations: Sequence[int],
    world: World,
    out_dir: pathlib.Path,
    extra: Mapping[str, Any],
    code_lists: observed.Lists | None = None,
) -> dict[str, Any]:
    """Replay every day on what `world` holds, then write the files and return the summary."""
    averages_by_clock = {clock: _averages_list(clock, stations, world) for clock in clocks}
    day_rows, hour_rows = [], []
    for day in days:
        for station_id in stations:
            whole, hourly = _whole_day_rows(
                label, day, station_id, decided, needs, averages_by_clock, world
            )
            day_rows += whole
            hour_rows += hourly
    scored = report.Scored(day_rows, hour_rows)
    summary = report.summarise(label, scored, [fill.name for fill in FILLS]) | dict(extra)
    if code_lists is not None:
        summary["observed"] = _observed(code_lists, averages_by_clock, stations, clocks, world)
    report.write_files(out_dir, summary, scored)
    return summary


def _observed(
    code_lists: observed.Lists,
    averages_by_clock: Mapping[datetime.datetime, Sequence[rungs.AveragesNeed]],
    stations: Sequence[int],
    clocks: Sequence[datetime.datetime],
    world: World,
) -> dict[str, Any]:
    """The observed-only score (`observed`) of code's list and of the averages list.

    Code's list is scored on its needs above 0 and, apart, on every station listed; both
    lists are also scored cut to the same number of flags at each clock.
    """
    hours = {
        key: observed.Hour(
            row.readings_empty, row.readings_full, row.truck_in or 0, row.truck_out or 0
        )
        for key, row in world.hours.items()
        if _problem(row) is None and not row.is_dead
    }
    averages_lists = {
        clock: [
            observed.Listed(need.station_id, need.move.direction, need.move.bikes)
            for need in listed
        ]
        for clock, listed in averages_by_clock.items()
    }
    found = observed.troubles(hours, stations, clocks)
    count = lambda flagged: observed.count(flagged, hours, stations, clocks, found)
    code, averages = count(observed.flags(code_lists)), count(observed.flags(averages_lists))
    cut = observed.matched(observed.flags(code_lists), observed.flags(averages_lists))
    code_cut, averages_cut = count(cut[0]), count(cut[1])
    return {
        "code": observed.summarise(code),
        "code_listed_at_all": observed.summarise(
            count(observed.flags(code_lists, need_above_0=False))
        ),
        "averages": observed.summarise(averages),
        "code_minus_averages": observed.paired(code, averages),
        "matched": {
            "code": observed.summarise(code_cut),
            "averages": observed.summarise(averages_cut),
            "code_minus_averages": observed.paired(code_cut, averages_cut),
        },
    }


async def _decided(
    session: sqlalchemy.ext.asyncio.AsyncSession, hour_ids: Sequence[uuid.UUID]
) -> list[Decided]:
    """The agent's saved move at each station and clock of the hours."""
    found = await session.scalars(
        sqlalchemy.select(tables.StationDecision)
        .where(tables.StationDecision.hour_id.in_(hour_ids))
        .order_by(tables.StationDecision.clock, tables.StationDecision.station_id)
    )
    return [
        Decided(
            clock=made.clock,
            station_id=made.station_id,
            agent=_move(made.clock, made.direction, made.bikes_needed, made.deadline_ts),
        )
        for made in found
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


def _code_list(
    stations: Sequence[job_needs.StationNow],
    chosen: NeedListSettings,
    order: job_needs.Order,
    rule: Sizing,
    usual: Mapping[int, Sequence[HourRiders] | None],
    *,
    earlier_cap: int | None = None,
    drop_zero: bool = False,
) -> list[job_needs.Need]:
    """Code's need list at one clock, each move sized by `rule`.

    The job's own list (`needs.need_list`), unless `earlier_cap` asks for the earlier
    design (see `score_code_days`). `usual` holds each station's usual riders of the
    3 hours, for the `usual_floor` rule.
    """
    worked = [
        _sized(station, chosen.threshold, rule, usual.get(station.station_id))
        for station in stations
    ]
    if earlier_cap is None:
        return job_needs.need_list(worked, order=order)
    candidates = [
        need for need in worked if need.candidate and (need.bikes_needed or not drop_zero)
    ]
    # The job's own order, which never reads the number of bikes; each need counts as one
    # bike only so that the job's list, which drops needs of 0, ranks them all.
    ranked = job_needs.need_list(
        [need.model_copy(update={"bikes_needed": 1}) for need in candidates], order=order
    )
    by_station = {need.station_id: need for need in candidates}
    return [by_station[need.station_id] for need in ranked[:earlier_cap]]


def _sized(
    station: job_needs.StationNow,
    threshold: decimal.Decimal,
    rule: Sizing,
    usual: Sequence[HourRiders] | None = None,
) -> job_needs.Need:
    """Code's need for one station, its number of bikes from `rule` (`sizing.RULES`)."""
    need = job_needs.work_out(station, threshold=threshold)
    if rule == "code" or need.direction is None or station.forecast is None:
        return need
    bikes = sizing.bikes(
        rule,
        bikes=need.bikes_now or 0,
        docks=need.docks or 0,
        direction=need.direction,
        at_step=need.by_when_step or 0,
        forecast=station.forecast,
        usual=usual,
    )
    return need.model_copy(update={"bikes_needed": bikes})


async def usual_ahead(
    session: sqlalchemy.ext.asyncio.AsyncSession, stations: Sequence[int], clock: datetime.datetime
) -> dict[int, list[HourRiders] | None]:
    """Each station's usual riders of the 3 hours after `clock`, as of `clock`.

    The hours match by Paris clock hour and kind of day. A station is None if any of
    the 3 hours lacks its usual pick-ups or returns, even on the side that doesn't
    drive its move: then it keeps code's own sizing.
    """
    seen = await readers.usual_hours(session, stations, clock)
    ends = [clock + step * HOUR for step in range(1, STEPS + 1)]
    calendar = await readers.calendar_hours(session, ends)
    found: dict[int, list[HourRiders] | None] = {}
    for station in stations:
        hours = []
        for end in ends:
            day = calendar.get(end)
            usual = seen.get((station, day.paris_hour, day.working_day)) if day else None
            if usual is None or usual.pickups is None or usual.returns is None:
                break
            hours.append(HourRiders(usual.pickups, usual.returns))
        found[station] = hours if len(hours) == STEPS else None
    return found


def _need_move(need: job_needs.Need) -> Move:
    """Code's proposal for a listed need: a 0-bike need is no move, as the job saves it."""
    if not need.bikes_needed or need.direction is None:
        return NO_MOVE
    return Move(need.direction, need.bikes_needed, max((need.by_when_step or 1) - 1, 0))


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
            served=await readers.served_rates(session, stations, moment),
            seen=await readers.usual_hours(session, stations, moment),
        )
        for moment in moments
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
    if row.flow_marks != readers.FLOW_MARKS_IN_AN_HOUR:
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
    riders (spec: a dead station's riders aren't counted). An hour or quarter-hour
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
    """One station's Paris day, replayed hour by hour with each rung's applied moves.

    `hours` holds, for each hour of the day in order, the riders each rung turned away
    in it, or why the hour was left out. `applied` is each rung's applied moves.
    """

    hours: list[dict[str, float] | str]
    applied: dict[str, list[tuple[datetime.datetime, Move]]]


def _day_play(
    station_id: int,
    day: datetime.date,
    proposals: Mapping[str, Sequence[tuple[datetime.datetime, Move]]],
    rule: FillRule,
    world: World,
) -> DayPlay:
    """Replay one station's day for every rung, skipping each hour that can't be scored.

    An hour left out is skipped: no move is applied in it and its riders aren't
    played. The station's replay then starts again at the next good hour from its
    real count, so the riders turned away up to any hour never change once that hour
    is scored. Each rung's moves are applied at their deadline's hour by `_applied`,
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
        rung: _applied(
            [(clock, move) for clock, move in moves if hour_of(clock, move) in good], hour_of
        )
        for rung, moves in proposals.items()
    }
    played: dict[int, dict[str, float]] = collections.defaultdict(dict)
    for first, last, (bikes, docks) in runs:
        riders = [
            one
            for slices in found[first : last + 1]
            if not isinstance(slices, str)
            for one in slices
        ]
        for rung, moves in applied.items():
            # A move outside this run falls on no slice of it, so the replay never makes it.
            shifted = [
                dataclasses.replace(move, at_hour=(hour_of(clock, move) - first) * rule.per_hour)
                for clock, move in moves
            ]
            lost = play_slices(bikes, docks, riders, *shifted)
            for offset in range(last - first + 1):
                part = lost[offset * rule.per_hour : (offset + 1) * rule.per_hour]
                played[first + offset][rung] = sum(one.total for one in part)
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
    """The averages rung's need list at `clock`: every need above 0 bikes, as code's list."""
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
    return rungs.averages_list(found)


def _whole_day_rows(
    label: str,
    day: datetime.date,
    station_id: int,
    decided: Sequence[Decided],
    needs: Mapping[tuple[datetime.datetime, int], Move],
    averages: Mapping[datetime.datetime, Sequence[rungs.AveragesNeed]],
    world: World,
) -> tuple[list[Row], list[Row]]:
    """One row per estimate for one station's whole Paris day, and one row per hour at the main one.

    The day is replayed by `_day_play`: hours that can't be scored are skipped and the
    station restarts from its real count after them, and each rung's moves of the day
    are applied in the order they land, at their deadline's hour, by `_applied`: the
    newest advice wins an hour two moves land in, and a move applies only if none was
    applied at the station in the `GAP_HOURS` hours before its own. A move of 0 bikes
    is never applied. The hour rows hold the riders each rung turned away in that hour, from
    the same replay, so a running total of them never changes once an hour is scored.
    """
    ends = day_hour_ends(day)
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
    }
    rows, hour_rows = [], []
    for rule in FILLS:
        played = _day_play(station_id, day, proposals, rule, world)
        left_out = [why for why in played.hours if isinstance(why, str)]
        good = [hour for hour in played.hours if not isinstance(hour, str)]
        row: Row = common | {
            "fill": rule.name,
            "step": rule.step,
            "scored": bool(good),
            "why_not_scored": "" if good else collections.Counter(left_out).most_common(1)[0][0],
            "unscored_hours": len(left_out),
        }
        for rung in proposals:
            row[rung] = round(sum(hour[rung] for hour in good), 6)
            row[f"{rung}_moves"] = len(played.applied[rung])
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
                | {rung: round(hour[rung], 6) for rung in proposals}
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
