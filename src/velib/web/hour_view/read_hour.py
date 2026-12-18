"""The page's reads: the stations and run sets, one hour of one set, and one run's trace.

Each function takes a read-only session (see `databases.py`) and reads the agent's
tables through their models in `velib.agent.tables`.
"""

import dataclasses
import datetime
import itertools
import uuid
import zoneinfo
from collections.abc import Mapping, Sequence
from typing import Any, Final

import sqlalchemy
import sqlalchemy.ext.asyncio
import sqlalchemy.orm

from velib.agent.job.setup.settings import development_stations
from velib.agent.station_agent import llm, loop
from velib.agent.station_agent.prompts.system_message import LOOKUP_TOOLS
from velib.agent.tables import (
    AgentHour,
    AgentRun,
    AgentRunStatus,
    Anomaly,
    AnomalyKind,
    AnomalyOutcome,
    DecisionSource,
    Direction,
    Explained,
    HourStatus,
    Need,
    NeedStatus,
    RunKind,
    StationDecision,
    Task,
    ToolCall,
)
from velib.shared.database_tables import Station
from velib.web import schemas, tab_run_sets
from velib.web.hour_view import agent_trace, day_total, judge_marks

type Session = sqlalchemy.ext.asyncio.AsyncSession

HOUR = datetime.timedelta(hours=1)


def last_whole_hour(now: datetime.datetime) -> datetime.datetime:
    """The end of the last whole hour at `now`: the live job's newest clock."""
    return now.astimezone(datetime.UTC).replace(minute=0, second=0, microsecond=0)


@dataclasses.dataclass(frozen=True)
class _Tally:
    """A run set's station runs: how many, under which rules, and when the latest was saved."""

    station_runs: int
    prompt_versions: list[str]
    saved: datetime.datetime | None

    def fields(self, hour_started: datetime.datetime | None) -> dict[str, Any]:
        """The run set's fields from this tally; its latest activity is a run or an hour."""
        times = [time for time in (hour_started, self.saved) if time is not None]
        return {
            "station_runs": self.station_runs,
            "prompt_versions": self.prompt_versions,
            "last_run_at": max(times, default=None),
        }


_NO_RUNS: Final = _Tally(0, [], None)


async def overview(
    session: Session, source: schemas.SourceName, now: datetime.datetime
) -> schemas.Overview:
    """The ten stations, and the run sets this source shows, each with its hours.

    Which sets each source shows is `tab_run_sets`'s rule. Live has one set, there even before
    its first hour: the assignment week, the live job's hours and the past sets' hours
    together. Development has the other replay sets, the one run most recently first.
    """
    ids = development_stations()
    found = {
        station.station_id: station
        for station in await session.scalars(
            sqlalchemy.select(Station).where(Station.station_id.in_(ids))
        )
    }
    stations = [
        schemas.Station(
            station_id=station.station_id,
            name=station.name,
            latitude=station.latitude,
            longitude=station.longitude,
            docks=station.capacity,
        )
        for station in (found.get(station_id) for station_id in ids)
        if station is not None
    ]
    rows = await session.execute(
        sqlalchemy.select(
            AgentHour.label,
            AgentHour.clock,
            AgentHour.status,
            AgentHour.started_at,
            AgentHour.run_kind,
        )
        .where(tab_run_sets.shown(source, AgentHour.run_kind, AgentHour.label))
        .order_by(AgentHour.label, AgentHour.clock)
    )
    by_label = {
        label: list(group) for label, group in itertools.groupby(rows, key=lambda row: row.label)
    }
    run_rows = await session.execute(
        sqlalchemy.select(
            AgentRun.label,
            sqlalchemy.func.count(),
            sqlalchemy.func.max(
                sqlalchemy.func.coalesce(AgentRun.finished_at, AgentRun.started_at)
            ),
            sqlalchemy.func.array_agg(sqlalchemy.distinct(AgentRun.prompt_version)),
        )
        .where(
            tab_run_sets.shown(source, AgentRun.run_kind, AgentRun.label),
            AgentRun.task == Task.STATION,
        )
        .group_by(AgentRun.label)
    )
    tallies = {
        label: _Tally(count, sorted(versions), saved) for label, count, saved, versions in run_rows
    }

    if source == "live":
        # The week's hours in clock order, past and live; a clock run both ways shows live,
        # unless the live job only marked it missed. Two past sets on one clock show the
        # lowest label, as `_week_hour` does.
        by_clock: dict[datetime.datetime, Any] = {}
        for row in sorted(
            (row for set_rows in by_label.values() for row in set_rows),
            key=lambda row: (
                _live_missed(row.run_kind, row.status),
                row.run_kind != RunKind.LIVE,
                row.label or "",
            ),
        ):
            by_clock.setdefault(row.clock, row)
        week_rows = [by_clock[clock] for clock in sorted(by_clock)]
        week_tally = _Tally(
            sum(tally.station_runs for tally in tallies.values()),
            sorted({version for tally in tallies.values() for version in tally.prompt_versions}),
            max((t.saved for t in tallies.values() if t.saved is not None), default=None),
        )
        run_sets = [
            schemas.RunSet(
                run_kind=RunKind.LIVE,
                label=None,
                hours=[
                    schemas.HourMark(clock=row.clock, state=row.status, run_kind=row.run_kind)
                    for row in week_rows
                ],
                first_clock=week_rows[0].clock if week_rows else None,
                last_clock=last_whole_hour(now) if week_rows else None,
                # The live set is its hours: with none yet, it has no runs to name it by.
                **(week_tally if week_rows else _NO_RUNS).fields(
                    max(
                        (row.started_at for set_rows in by_label.values() for row in set_rows),
                        default=None,
                    )
                ),
            )
        ]
    else:
        run_sets = [
            schemas.RunSet(
                run_kind=RunKind.REPLAY,
                label=label,
                hours=[
                    schemas.HourMark(clock=row.clock, state=row.status, run_kind=row.run_kind)
                    for row in set_rows
                ],
                first_clock=set_rows[0].clock,
                last_clock=set_rows[-1].clock,
                **tallies.get(label, _NO_RUNS).fields(max(row.started_at for row in set_rows)),
            )
            for label, set_rows in by_label.items()
            if label is not None
        ]
        run_sets.sort(key=lambda run_set: run_set.last_run_at or now, reverse=True)
    return schemas.Overview(source=source, stations=stations, run_sets=run_sets)


async def _labels_of_runs(session: Session, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """For each run, its labels mapped to the tool call that made them."""
    calls = await session.scalars(
        sqlalchemy.select(ToolCall)
        .where(ToolCall.agent_run_id.in_(run_ids))
        .order_by(ToolCall.agent_run_id, ToolCall.seq)
    )
    return {
        run_id: agent_trace.label_index(list(group))
        for run_id, group in itertools.groupby(calls, key=lambda call: call.agent_run_id)
    }


def move(direction: str | None, bikes_needed: int, by_when: str | None) -> schemas.Move:
    """A move as the page shows it."""
    return schemas.Move(
        direction=Direction(direction) if direction else None,
        bikes_needed=bikes_needed,
        by_when=by_when,
    )


def _decision(
    row: StationDecision, labels: dict[str, int], judged: judge_marks.Marks | None = None
) -> schemas.Decision:
    """A saved decision as the page shows it, its reasons cut into cited passages.

    With the judges' marks, it carries the trace judge's verdicts, and each passage the
    facts that rest on its labels.
    """
    found = judged or judge_marks.Marks()
    reports = [report for report in row.reports or [] if isinstance(report, Mapping)]
    texts = [row.reason, *(r.get("reason") for r in reports)]
    placed = (
        judge_marks.place([t if isinstance(t, str) else None for t in texts], found.claims)
        if found.claims
        else [None] * len(texts)
    )
    return schemas.Decision(
        source=DecisionSource(row.source),
        move=move(row.direction, row.bikes_needed, row.by_when),
        reason=agent_trace.passages(row.reason, labels, placed[0]),
        reports=[
            agent_trace.report(report, labels, at)
            for report, at in zip(reports, placed[1:], strict=True)
        ],
        agent_run_id=row.agent_run_id,
        on_need_list=row.on_need_list,
        anomaly_fired=row.anomaly_fired,
        move_verdict=found.move,
        reports_verdict=found.reports,
    )


def _display(
    rank: int | None,
    anomaly: schemas.Anomaly | None,
    decision: schemas.Decision | None,
) -> schemas.Display:
    """How a station shows: a card, folded under the map, or not at all.

    A card when the operator has something to read: the move moves bikes, a report asks a
    person to act, the run failed, or an anomaly went to the agent, whatever it decided.
    A station code listed (`rank`) whose run hasn't answered yet also gets one, pending.
    Every other station that ran folds
    under the map, its run one click away. An anomaly held back as a repeat had no run.
    """
    if decision is None:
        return schemas.Display.NONE if rank is None else schemas.Display.CARD
    something_to_read = (
        decision.move.bikes_needed > 0
        or decision.source == DecisionSource.FAILED
        or any(report.kind.needs_action for report in decision.reports)
        or (anomaly is not None and anomaly.outcome == AnomalyOutcome.SENT)
    )
    return schemas.Display.CARD if something_to_read else schemas.Display.CHECKED


def _live_missed(run_kind: str, status: str) -> bool:
    """Whether a row is the live job's mark of an hour it never ran: it sorts last on its clock."""
    return run_kind == RunKind.LIVE and status == HourStatus.MISSED


async def _week_hour(session: Session, clock: datetime.datetime) -> AgentHour | None:
    """The live tab's hour at `clock`: the live one if saved, else a past set's.

    A live hour the job only marked as missed gives way to a past set's run of it.
    """
    return await session.scalar(
        sqlalchemy.select(AgentHour)
        .where(
            AgentHour.clock == clock,
            tab_run_sets.shown("live", AgentHour.run_kind, AgentHour.label),
        )
        .order_by(
            sqlalchemy.and_(
                AgentHour.run_kind == RunKind.LIVE, AgentHour.status == HourStatus.MISSED
            ),
            AgentHour.run_kind != RunKind.LIVE,
            AgentHour.label,
        )
        .limit(1)
    )


async def _week_total(session: Session, clock: datetime.datetime) -> tuple[RunKind, list[str]]:
    """Whose running total the live tab shows at `clock`: its day's past set if it has one.

    A past set scored with the live hours joined in holds the whole day's joint total, so
    on its day the live rows are never read; an hour it has no row for shows no total.
    """
    labels = (await tab_run_sets.past_days(session)).get(
        clock.astimezone(zoneinfo.ZoneInfo(tab_run_sets.PARIS)).date(), []
    )
    return (RunKind.REPLAY, labels) if labels else (RunKind.LIVE, [])


async def hour(
    session: Session, source: schemas.SourceName, clock: datetime.datetime, label: str | None
) -> schemas.Hour:
    """One clock hour of the live tab's week (`label` None) or of replay set `label`.

    The hour says how it truly ran: a past hour on the live tab keeps its replay kind
    and its label.
    """
    if source == "live":
        row = await _week_hour(session, clock)
        run_kind, label = (RunKind(row.run_kind), row.label) if row else (RunKind.LIVE, None)
        total_kind, total_labels = await _week_total(session, clock)
    else:
        run_kind = RunKind.REPLAY
        row = await session.scalar(
            sqlalchemy.select(AgentHour).where(
                AgentHour.clock == clock,
                AgentHour.run_kind == run_kind,
                AgentHour.label == label,
            )
        )
        total_kind, total_labels = run_kind, [label] if label else []
    ranks: dict[int, int | None] = {}
    anomalies: dict[int, schemas.Anomaly] = {}
    decisions: dict[int, schemas.Decision] = {}
    if row is not None:
        for need in await session.scalars(
            sqlalchemy.select(Need).where(
                Need.hour_id == row.hour_id, Need.status == NeedStatus.LISTED
            )
        ):
            ranks[need.station_id] = need.rank
        for anomaly in await session.scalars(
            sqlalchemy.select(Anomaly).where(Anomaly.hour_id == row.hour_id)
        ):
            anomalies[anomaly.station_id] = schemas.Anomaly(
                kind=AnomalyKind(anomaly.kind),
                outcome=AnomalyOutcome(anomaly.outcome),
                explained=Explained(anomaly.explained) if anomaly.explained else None,
                trips_real=anomaly.trips_real,
                trips_bottom=anomaly.trips_bottom,
                trips_middle=anomaly.trips_middle,
                trips_top=anomaly.trips_top,
            )
        saved = list(
            await session.scalars(
                sqlalchemy.select(StationDecision).where(StationDecision.hour_id == row.hour_id)
            )
        )
        run_ids = [d.agent_run_id for d in saved if d.agent_run_id is not None]
        labels = await _labels_of_runs(session, run_ids)
        judged = await judge_marks.of_runs(session, run_ids)
        decisions = {
            d.station_id: _decision(
                d,
                labels.get(d.agent_run_id, {}) if d.agent_run_id else {},
                judged.get(d.agent_run_id) if d.agent_run_id else None,
            )
            for d in saved
        }
    stations = [
        schemas.StationHour(
            station_id=station_id,
            display=_display(
                ranks.get(station_id), anomalies.get(station_id), decisions.get(station_id)
            ),
            rank=ranks.get(station_id),
            anomaly=anomalies.get(station_id),
            decision=decisions.get(station_id),
        )
        for station_id in development_stations()
    ]
    return schemas.Hour(
        clock=clock,
        run_kind=run_kind,
        label=label,
        state=schemas.HourState(row.status) if row else schemas.HourState.NO_RECORD,
        why=row.why if row else None,
        started_at=row.started_at if row else None,
        finished_at=row.finished_at if row else None,
        stations=stations,
        day_saves_so_far=await day_total.day_saves_so_far(session, total_kind, total_labels, clock),
    )


def _tool_definition(definition: dict) -> schemas.ToolDefinition:
    """A tool definition in the chat completions shape, flattened for the page."""
    function = definition["function"]
    return schemas.ToolDefinition(
        name=function["name"],
        description=function["description"],
        parameters=function["parameters"],
    )


def _settings(saved: dict[str, Any] | None) -> schemas.RunSettings:
    """The run's own settings when it saved them; else the code's, marked as not saved."""
    if saved is None:
        return schemas.RunSettings(
            saved_with_run=False,
            reasoning_effort=llm.REASONING_EFFORT,
            max_turns=loop.MAX_TURNS,
            lookup_tools=[_tool_definition(t) for t in LOOKUP_TOOLS],
            saved=None,
        )
    return schemas.RunSettings(
        saved_with_run=True,
        reasoning_effort=str(saved.get("reasoning_effort", "")),
        max_turns=int(saved.get("max_turns", 0)),
        lookup_tools=[
            _tool_definition(t)
            for t in saved.get("tools", [])
            if isinstance(t, dict) and "function" in t
        ],
        saved=saved,
    )


def _same_label(
    column: sqlalchemy.orm.InstrumentedAttribute[str | None], label: str | None
) -> sqlalchemy.ColumnElement[bool]:
    """A filter on a run set's label, where the live set's label is NULL."""
    return column.is_(None) if label is None else column == label


async def _neighbour(
    session: Session, source: schemas.SourceName, found: AgentRun, *, later: bool
) -> tuple[uuid.UUID, datetime.datetime] | tuple[None, None]:
    """The station's nearest run before (or after) this one, and its hour.

    In development, in the same run set. On the live tab, anywhere in the week it
    shows, so the arrows step from a past set's runs on to the live ones.
    """
    same_set = (
        tab_run_sets.shown("live", AgentRun.run_kind, AgentRun.label)
        if source == "live"
        else sqlalchemy.and_(
            AgentRun.run_kind == found.run_kind, _same_label(AgentRun.label, found.label)
        )
    )
    if found.clock is None:
        return None, None
    order = (
        (AgentRun.clock, AgentRun.started_at)
        if later
        else (
            AgentRun.clock.desc(),
            AgentRun.started_at.desc(),
        )
    )
    row = (
        await session.execute(
            sqlalchemy.select(AgentRun.agent_run_id, AgentRun.clock)
            .where(
                AgentRun.station_id == found.station_id,
                same_set,
                AgentRun.clock > found.clock if later else AgentRun.clock < found.clock,
            )
            .order_by(*order)
            .limit(1)
        )
    ).first()
    # The query keeps clock > or < a set clock, so a row found always has one.
    return (row.agent_run_id, row.clock) if row and row.clock else (None, None)


async def run(
    session: Session, agent_run_id: uuid.UUID, source: schemas.SourceName
) -> schemas.Trace | None:
    """One agent run's whole trace, or None when the source shows no such run."""
    found = await session.get(AgentRun, agent_run_id)
    if found is None or not tab_run_sets.shows(source, found.run_kind, found.label):
        return None
    calls = list(
        await session.scalars(
            sqlalchemy.select(ToolCall)
            .where(ToolCall.agent_run_id == agent_run_id)
            .order_by(ToolCall.seq)
        )
    )
    station = await session.get(Station, found.station_id)
    saved = await session.scalar(
        sqlalchemy.select(StationDecision).where(StationDecision.agent_run_id == agent_run_id)
    )
    messages = found.messages or []

    def opening(index: int) -> str:
        """The content of one of the first two messages: the instructions, the context."""
        return str(messages[index].get("content", "")) if len(messages) > index else ""

    previous_run, previous_clock = await _neighbour(session, source, found, later=False)
    next_run, next_clock = await _neighbour(session, source, found, later=True)
    return schemas.Trace(
        agent_run_id=found.agent_run_id,
        station_id=found.station_id,
        station_name=station.name if station else None,
        clock=found.clock,
        run_kind=RunKind(found.run_kind),
        label=found.label,
        task=found.task,
        model=found.model,
        prompt_version=found.prompt_version,
        status=AgentRunStatus(found.status),
        error=found.error,
        turns=found.turns,
        started_at=found.started_at,
        finished_at=found.finished_at,
        input_tokens=found.input_tokens,
        output_tokens=found.output_tokens,
        cost_usd=float(found.cost_usd) if found.cost_usd is not None else None,
        settings=_settings(found.settings),
        system_prompt=opening(0),
        context=opening(1),
        steps=agent_trace.steps(messages, calls, found.reply_seconds),
        decision=(
            _decision(
                saved,
                agent_trace.label_index(calls),
                (await judge_marks.of_runs(session, [found.agent_run_id])).get(found.agent_run_id),
            )
            if saved
            else None
        ),
        previous_run=previous_run,
        previous_run_clock=previous_clock,
        next_run=next_run,
        next_run_clock=next_clock,
    )
