"""The page's reads: the stations and run sets, one hour of one set, and one run's trace.

Each function takes a read-only session (see `sources.py`) and reads the agent's
tables through their models in `velib.agent.tables`.
"""

import dataclasses
import datetime
import itertools
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

import sqlalchemy
import sqlalchemy.dialects.postgresql as postgresql
import sqlalchemy.ext.asyncio
import sqlalchemy.orm

from velib.agent import tables
from velib.agent.job.settings import development_stations
from velib.agent.review import loop, model
from velib.agent.review.station.prompt import LOOKUP_TOOLS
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
    Need,
    NeedStatus,
    RunKind,
    StationDecision,
    Task,
    ToolCall,
)
from velib.models import Station
from velib.web import evals, marks, schemas, trace

type Session = sqlalchemy.ext.asyncio.AsyncSession

HOUR = datetime.timedelta(hours=1)


def last_whole_hour(now: datetime.datetime) -> datetime.datetime:
    """The end of the last whole hour at `now`: the live job's newest clock."""
    return now.astimezone(datetime.UTC).replace(minute=0, second=0, microsecond=0)


# Which runs each source shows: live shows the live job's runs only, so a backtest can
# never appear there; the development week shows the replay sets, the agent's runs on
# past hours. Both may read the same database: the run kind alone keeps them apart.
KIND_OF_SOURCE: Final[dict[schemas.SourceName, RunKind]] = {
    "live": RunKind.LIVE,
    "development": RunKind.REPLAY,
}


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

    Live has one set, the live job's, there even before its first hour. Development
    has the replay sets, the one run most recently first.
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
    kind = KIND_OF_SOURCE[source]
    rows = await session.execute(
        sqlalchemy.select(AgentHour.label, AgentHour.clock, AgentHour.status, AgentHour.started_at)
        .where(AgentHour.run_kind == kind)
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
        .where(AgentRun.run_kind == kind, AgentRun.task == Task.STATION)
        .group_by(AgentRun.label)
    )
    tallies = {
        label: _Tally(count, sorted(versions), saved) for label, count, saved, versions in run_rows
    }

    if kind == RunKind.LIVE:
        live_rows = by_label.get(None, [])
        run_sets = [
            schemas.RunSet(
                run_kind=RunKind.LIVE,
                label=None,
                hours=[schemas.HourMark(clock=row.clock, state=row.status) for row in live_rows],
                first_clock=live_rows[0].clock if live_rows else None,
                last_clock=last_whole_hour(now) if live_rows else None,
                # The live set is its hours: with none yet, it has no runs to name it by.
                **(tallies.get(None, _NO_RUNS) if live_rows else _NO_RUNS).fields(
                    max((row.started_at for row in live_rows), default=None)
                ),
            )
        ]
    else:
        run_sets = [
            schemas.RunSet(
                run_kind=RunKind.REPLAY,
                label=label,
                hours=[schemas.HourMark(clock=row.clock, state=row.status) for row in set_rows],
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
        run_id: trace.label_index(list(group))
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
    row: StationDecision, labels: dict[str, int], judged: marks.Marks | None = None
) -> schemas.Decision:
    """A saved decision as the page shows it, its reasons cut into cited passages.

    With the judges' marks, it carries the trace judge's verdicts, and each passage the
    facts that rest on its labels.
    """
    found = judged or marks.Marks()
    reports = [report for report in row.reports or [] if isinstance(report, Mapping)]
    texts = [row.reason, *(r.get("reason") for r in reports)]
    placed = (
        marks.place([t if isinstance(t, str) else None for t in texts], found.claims)
        if found.claims
        else [None] * len(texts)
    )
    return schemas.Decision(
        source=DecisionSource(row.source),
        decision=tables.Decision(row.decision) if row.decision else None,
        move=move(row.direction, row.bikes_needed, row.by_when),
        reason=trace.passages(row.reason, labels, placed[0]),
        reports=[
            trace.report(report, labels, at) for report, at in zip(reports, placed[1:], strict=True)
        ],
        agent_run_id=row.agent_run_id,
        on_need_list=row.on_need_list,
        anomaly_fired=row.anomaly_fired,
        move_verdict=found.move,
        reports_verdict=found.reports,
    )


def _display(
    proposal: schemas.Proposal | None,
    anomaly: schemas.Anomaly | None,
    decision: schemas.Decision | None,
) -> schemas.Display:
    """How a station shows: a card, folded under the map, or not at all.

    A card when the operator has something to read: the saved move (the agent's, or
    code's fallback) moves bikes, a report asks a person to act, or an anomaly went to
    the agent, whatever it decided. A station code listed whose run hasn't answered
    yet also gets one, with code's move, pending. Every other station that ran folds
    under the map, its run one click away. An anomaly held back as a repeat had no run.
    """
    if decision is None:
        return schemas.Display.CARD if proposal else schemas.Display.NONE
    something_to_read = (
        decision.move.bikes_needed > 0
        or any(report.kind.needs_action for report in decision.reports)
        or (anomaly is not None and anomaly.outcome == AnomalyOutcome.SENT)
    )
    return schemas.Display.CARD if something_to_read else schemas.Display.CHECKED


async def hour(session: Session, clock: datetime.datetime, label: str | None) -> schemas.Hour:
    """One clock hour of the live set (`label` None) or of replay set `label`."""
    run_kind = RunKind.LIVE if label is None else RunKind.REPLAY
    row = await session.scalar(
        sqlalchemy.select(AgentHour).where(
            AgentHour.clock == clock,
            AgentHour.run_kind == run_kind,
            AgentHour.label.is_(None) if label is None else AgentHour.label == label,
        )
    )
    proposals: dict[int, schemas.Proposal] = {}
    anomalies: dict[int, schemas.Anomaly] = {}
    decisions: dict[int, schemas.Decision] = {}
    if row is not None:
        for need in await session.scalars(
            sqlalchemy.select(Need).where(
                Need.hour_id == row.hour_id, Need.status == NeedStatus.LISTED
            )
        ):
            proposals[need.station_id] = schemas.Proposal(
                rank=need.rank or 0,
                move=move(need.direction, need.bikes_needed or 0, need.by_when),
                chance=need.chance or 0.0,
            )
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
        judged = await marks.of_runs(session, run_ids)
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
                proposals.get(station_id), anomalies.get(station_id), decisions.get(station_id)
            ),
            proposal=proposals.get(station_id),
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
        day_saves_so_far=await evals.day_saves_so_far(session, run_kind, label, clock),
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
            reasoning_effort=model.REASONING_EFFORT,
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


async def _proposal(session: Session, found: AgentRun) -> schemas.Proposal | None:
    """Code's own proposal for the run's station in the run's hour, if code listed it."""
    need = await session.scalar(
        sqlalchemy.select(Need)
        .join(AgentHour, AgentHour.hour_id == Need.hour_id)
        .where(
            AgentHour.clock == found.clock,
            AgentHour.run_kind == found.run_kind,
            _same_label(AgentHour.label, found.label),
            Need.station_id == found.station_id,
            Need.status == NeedStatus.LISTED,
        )
    )
    if need is None:
        return None
    return schemas.Proposal(
        rank=need.rank or 0,
        move=move(need.direction, need.bikes_needed or 0, need.by_when),
        chance=need.chance or 0.0,
    )


def _same_label(
    column: sqlalchemy.orm.InstrumentedAttribute[str | None], label: str | None
) -> sqlalchemy.ColumnElement[bool]:
    """A filter on a run set's label, where the live set's label is NULL."""
    return column.is_(None) if label is None else column == label


async def _neighbour(
    session: Session, found: AgentRun, *, later: bool
) -> tuple[uuid.UUID, datetime.datetime] | tuple[None, None]:
    """The station's nearest run before (or after) this one in the same run set, and its hour."""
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
                AgentRun.run_kind == found.run_kind,
                _same_label(AgentRun.label, found.label),
                AgentRun.clock > found.clock if later else AgentRun.clock < found.clock,
            )
            .order_by(*order)
            .limit(1)
        )
    ).first()
    # The query keeps clock > or < a set clock, so a row found always has one.
    return (row.agent_run_id, row.clock) if row and row.clock else (None, None)


# agent.agent_runs.reply_seconds comes with the agent's migration 9f1c2e7a4b60, which a
# database may not have yet; this branch's AgentRun model doesn't know it either.
_RUN_TIMES = sqlalchemy.table(
    "agent_runs",
    sqlalchemy.column("agent_run_id", sqlalchemy.Uuid),
    sqlalchemy.column("reply_seconds", postgresql.ARRAY(sqlalchemy.Double)),
    schema="agent",
)
_COLUMNS = sqlalchemy.table(
    "columns",
    sqlalchemy.column("table_schema"),
    sqlalchemy.column("table_name"),
    sqlalchemy.column("column_name"),
    schema="information_schema",
)


async def _reply_seconds(session: Session, agent_run_id: uuid.UUID) -> list[float] | None:
    """How long each of the run's replies took, or None: the database has no such column
    yet (information_schema lists only columns this login has rights on), or the run is
    older than it."""
    has_column = await session.scalar(
        sqlalchemy.select(
            sqlalchemy.exists().where(
                _COLUMNS.c.table_schema == "agent",
                _COLUMNS.c.table_name == "agent_runs",
                _COLUMNS.c.column_name == "reply_seconds",
            )
        )
    )
    if not has_column:
        return None
    return await session.scalar(
        sqlalchemy.select(_RUN_TIMES.c.reply_seconds).where(
            _RUN_TIMES.c.agent_run_id == agent_run_id
        )
    )


async def run(session: Session, agent_run_id: uuid.UUID, kind: RunKind) -> schemas.Trace | None:
    """One agent run's whole trace, or None when the source shows no such run."""
    found = await session.get(AgentRun, agent_run_id)
    if found is None or found.run_kind != kind:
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

    previous_run, previous_clock = await _neighbour(session, found, later=False)
    next_run, next_clock = await _neighbour(session, found, later=True)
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
        steps=trace.steps(messages, calls, await _reply_seconds(session, agent_run_id)),
        decision=(
            _decision(
                saved,
                trace.label_index(calls),
                (await marks.of_runs(session, [found.agent_run_id])).get(found.agent_run_id),
            )
            if saved
            else None
        ),
        note_for_next_run=trace.passages(
            saved.note_for_next_run if saved else None, trace.label_index(calls)
        ),
        given_note=trace.given_note(opening(1)),
        proposal=await _proposal(session, found),
        previous_run=previous_run,
        previous_run_clock=previous_clock,
        next_run=next_run,
        next_run_clock=next_clock,
    )
