"""One hour of the agent job: wait for the forecast, work out both lists, run the agent, save.

The spec's "At a glance" and "When a run crashes" (agent-plan-v2):

1. Wait for the forecast made at the clock t, checking every 15 seconds. If it
   isn't in by 25 past, the hour is saved as missed, and never filled in later.
2. Work out the need list and the anomaly list, and save both.
3. Run the agent once for each station on either list, all at once, as async
   tasks in this one process. A run that fails gives its station code's
   proposal (the fallback); it never stops the others.
4. Save each station's answer as soon as its run ends, then (later) its live evals.

Every row hangs off one `agent_hours` row per clock and run set (live, or one
replay label). A rerun of the same clock and set deletes that row, and with it
the clock's needs, anomalies and decisions, before it starts: an hour never ends
up with two sets of answers, and a replay can never touch a live hour.
"""

import asyncio
import dataclasses
import datetime
import pathlib
import traceback
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from velib.agent import tables
from velib.agent.job.choosing import anomaly, needs
from velib.agent.job.gathering import context, inputs, readers
from velib.agent.job.setup import settings
from velib.agent.review import store
from velib.agent.review.loop import RunRecord, run_settings, run_task
from velib.agent.review.model import ChatModel
from velib.agent.review.station import answer as station_answer
from velib.agent.review.station import facts
from velib.agent.review.station.task import PROMPT_VERSION, TASK_NAME, StationTask
from velib.agent.review.tools.queries import ClockedQueries
from velib.agent.review.tools.search import LimitedSearch, SearchBackend
from velib.agent.review.tools.sql import QueryRunner
from velib.shared.models import StationHour

logger = structlog.get_logger()

HOUR: Final = datetime.timedelta(hours=1)
# How often the job looks for the forecast, and when it gives up on it.
POLL: Final = datetime.timedelta(seconds=15)
GIVE_UP_AFTER: Final = datetime.timedelta(minutes=25)
# The job stops its own runs here, a minute before Kubernetes stops the whole Job
# at 36 past, so each station still running gets its fallback saved.
STOP_RUNS_AFTER: Final = datetime.timedelta(minutes=35)
# A live hour row still "running" this long after its clock was never finished.
STALE_AFTER: Final = datetime.timedelta(minutes=36)
# How far back a live run looks for hours whose job never ran at all (a pod that
# never started, say), to save each one as missed.
NEVER_RAN_LOOKBACK: Final = datetime.timedelta(days=2)
# How far back the station's earlier answers go.
EARLIER_ANSWERS: Final = datetime.timedelta(hours=6)

# The forecast wait's pause; a test swaps in one that moves a fake clock.
_sleep = asyncio.sleep

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Clock = Callable[[], datetime.datetime]


@dataclasses.dataclass(frozen=True)
class RunSet:
    """Which set of answers an hour belongs to: live, or one labelled replay."""

    run_kind: tables.RunKind
    label: str | None

    @property
    def live(self) -> bool:
        """Whether this is the live set."""
        return self.run_kind == tables.RunKind.LIVE


# The live judges (velib.evals.judges.run.live_hook), handed a run whose own answer
# is committed, with its set and its station's facts (name and clock). The job never imports the evals: they import it.
type JudgeRun = Callable[[RunRecord, RunSet, facts.StationFacts], Awaitable[None]]


@dataclasses.dataclass(frozen=True)
class Tools:
    """What an agent run talks to: the model, the LLM's SQL runner and web search per clock.

    `judge_run` judges each run that ends with the agent's own answer, once it is saved;
    None judges nothing (replays are judged by command). `task` builds each station's
    run; only a test of another setup (`velib.evals.experiments`) gives another one.
    """

    model: ChatModel
    queries: QueryRunner
    search_for: Callable[[datetime.datetime], SearchBackend]
    judge_run: JudgeRun | None = None
    task: Callable[[facts.StationFacts], StationTask] = StationTask


@dataclasses.dataclass(frozen=True)
class HourSummary:
    """What one hour came to."""

    clock: datetime.datetime
    status: str
    listed: list[int]
    anomalies_sent: list[int]
    runs: dict[int, str]  # station -> "agent" or "fallback"
    cost_usd: float


def log_failure(event: str, error: BaseException, **fields: object) -> None:
    """Log an error's kind and the code lines it passed through, never its text.

    The text of a database error can hold the database's address.
    """
    frames = traceback.extract_tb(error.__traceback__)
    logger.error(
        event,
        **fields,
        error_type=type(error).__name__,
        at=[f"{pathlib.Path(f.filename).name}:{f.lineno} {f.name}" for f in frames[-6:]],
    )


async def _wait_for_forecast(
    sessions: Sessions, clock: datetime.datetime, run_set: RunSet, now: Clock, wait: bool
) -> tables.ForecastRun | None:
    """The forecast run made at `clock`, waiting for it if `wait`: every 15 s until 25 past."""
    give_up_at = clock + GIVE_UP_AFTER
    while True:
        async with sessions() as session:
            run = await inputs.forecast_run(session, clock, live_only=run_set.live)
        if run is not None or not wait or now() >= give_up_at:
            return run
        await _sleep(min(POLL, give_up_at - now()).total_seconds())


async def _open_hour(
    sessions: Sessions, clock: datetime.datetime, run_set: RunSet, now: Clock
) -> uuid.UUID:
    """Replace this clock's hour row in this run set with a fresh "running" one; return its id.

    Deleting the old row deletes its needs, anomalies and decisions with it. A live
    run also records the earlier live hours that never finished: one still
    "running" long after its clock (its job was stopped), and one with no row at
    all since the last live hour (its job never started). Both are saved as missed.
    """
    hours = tables.AgentHour
    same_set = (
        hours.run_kind == run_set.run_kind,
        hours.label.is_(None) if run_set.label is None else hours.label == run_set.label,
    )
    hour_id = uuid.uuid4()
    async with sessions.begin() as session:
        await session.execute(sqlalchemy.delete(hours).where(hours.clock == clock, *same_set))
        if run_set.live:
            await session.execute(
                sqlalchemy.update(hours)
                .where(
                    *same_set,
                    hours.status == tables.HourStatus.RUNNING,
                    hours.clock < now() - STALE_AFTER,
                )
                .values(status=tables.HourStatus.MISSED, why="The job stopped before it finished.")
            )
            never_ran_hours = await _hours_never_ran(session, clock, now)
            if never_ran_hours:
                # One line an alert can match: no pod logged anything for these hours.
                logger.warning(
                    "agent_hours_never_ran",
                    count=len(never_ran_hours),
                    first=min(never_ran_hours).isoformat(),
                    last=max(never_ran_hours).isoformat(),
                )
            for never_ran in never_ran_hours:
                session.add(
                    hours(
                        hour_id=uuid.uuid4(),
                        clock=never_ran,
                        run_kind=run_set.run_kind,
                        label=None,
                        status=tables.HourStatus.MISSED,
                        why="The job never ran for this hour.",
                        started_at=now(),
                        finished_at=now(),
                    )
                )
        session.add(
            hours(
                hour_id=hour_id,
                clock=clock,
                run_kind=run_set.run_kind,
                label=run_set.label,
                status=tables.HourStatus.RUNNING,
                started_at=now(),
            )
        )
    return hour_id


async def _hours_never_ran(
    session: sqlalchemy.ext.asyncio.AsyncSession, clock: datetime.datetime, now: Clock
) -> list[datetime.datetime]:
    """Live clocks before `clock` with no hour row, since the newest live hour (2 days at most).

    Before the first live hour there is nothing to record: the job wasn't live yet.
    """
    hours = tables.AgentHour
    newest = await session.scalar(
        sqlalchemy.select(sqlalchemy.func.max(hours.clock)).where(
            hours.run_kind == tables.RunKind.LIVE, hours.clock < clock
        )
    )
    if newest is None:
        return []
    start = max(newest + HOUR, readers.last_hour_end(now() - NEVER_RAN_LOOKBACK))
    return [start + step * HOUR for step in range(int((clock - start) / HOUR))]


async def _finished(sessions: Sessions, clock: datetime.datetime) -> bool:
    """Whether the live hour `clock` is saved and finished."""
    hours = tables.AgentHour
    async with sessions() as session:
        found = await session.scalar(
            sqlalchemy.select(hours.hour_id).where(
                hours.clock == clock,
                hours.run_kind == tables.RunKind.LIVE,
                hours.status == tables.HourStatus.OK,
            )
        )
    return found is not None


async def _close_hour(
    sessions: Sessions,
    hour_id: uuid.UUID,
    status: tables.HourStatus,
    now: Clock,
    *,
    why: str | None = None,
    forecast_run_id: uuid.UUID | None = None,
) -> None:
    """Mark the hour row finished, with its status."""
    async with sessions.begin() as session:
        await session.execute(
            sqlalchemy.update(tables.AgentHour)
            .where(tables.AgentHour.hour_id == hour_id)
            .values(status=status, why=why, finished_at=now(), forecast_run_id=forecast_run_id)
        )


async def _earlier_answers(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    station_id: int,
    clock: datetime.datetime,
    run_set: RunSet,
) -> list[facts.EarlierAnswer]:
    """The agent's own answers for this station in the last 6 hours, in this run set, oldest first.

    Fallbacks are left out: they are code's proposal, not an answer. Citation
    brackets are stripped, because a label points at nothing in a new run.
    """
    decisions, hours = tables.StationDecision, tables.AgentHour
    found = await session.scalars(
        sqlalchemy.select(decisions)
        .join(hours, hours.hour_id == decisions.hour_id)
        .where(
            decisions.station_id == station_id,
            decisions.source == tables.DecisionSource.AGENT,
            decisions.clock >= clock - EARLIER_ANSWERS,
            decisions.clock < clock,
            hours.run_kind == run_set.run_kind,
            hours.label.is_(None) if run_set.label is None else hours.label == run_set.label,
        )
        .order_by(decisions.clock)
    )
    # The columns hold only the values their CHECKs allow; validation reads them back as such.
    return [
        facts.EarlierAnswer.model_validate(
            {
                "paris_time": context.paris_moment(row.clock),
                "decision": row.decision,
                "direction": row.direction,
                "bikes_needed": row.bikes_needed,
                "by_when": row.by_when,
                "reason": station_answer.strip_citations(row.reason or ""),
                "note_for_next_run": (
                    None
                    if row.note_for_next_run is None
                    else station_answer.strip_citations(row.note_for_next_run)
                ),
                # Only the kind and the reason: a report saved under older instructions
                # may carry other keys, which are left out.
                "reports": [
                    {
                        "kind": report["kind"],
                        "reason": station_answer.strip_citations(report.get("reason") or ""),
                    }
                    for report in row.reports
                ],
            }
        )
        for row in found
        if row.decision is not None
    ]


def _need_row(
    hour_id: uuid.UUID,
    clock: datetime.datetime,
    need: needs.Need,
    rank: int | None,
    name: str | None,
    state: dict | None,
    steps: list[dict] | None,
    chosen: settings.NeedListSettings,
) -> tables.Need:
    """One `agent.needs` row: a listed station with its rank, or one skipped for a missing input."""
    # As in a saved decision: no deadline when no number of bikes helps.
    step = need.by_when_step if rank is not None and (need.bikes_needed or 0) > 0 else None
    by_when = context.by_when_label(clock, step) if step is not None else None
    return tables.Need(
        hour_id=hour_id,
        clock=clock,
        station_id=need.station_id,
        status=need.skipped or tables.NeedStatus.LISTED,
        rank=rank,
        name=name,
        bikes_now=need.bikes_now,
        docks=need.docks,
        direction=need.direction if rank is not None else None,
        bikes_needed=need.bikes_needed if rank is not None else None,
        by_when=by_when,
        deadline_ts=clock + max(step - 1, 0) * HOUR if step is not None else None,
        chance=need.chance if rank is not None else None,
        riders_expected=need.riders_expected if rank is not None else None,
        steps=steps,
        state=state,
        threshold=chosen.threshold,
        sizing_rule=chosen.sizing_rule,
    )


def _anomaly_row(
    hour_id: uuid.UUID,
    clock: datetime.datetime,
    station_id: int,
    reading: anomaly.Reading,
    outcome: anomaly.Outcome,
    forecast_run_id: uuid.UUID,
) -> tables.Anomaly:
    """One `agent.anomalies` row for a station that fired."""
    return tables.Anomaly(
        hour_id=hour_id,
        clock=clock,
        station_id=station_id,
        kind=reading.kind,
        forecast_run_id=forecast_run_id,
        trips_real=reading.trips_real,
        trips_bottom=reading.trips_bottom,
        trips_middle=reading.trips_middle,
        trips_top=reading.trips_top,
        pickups_real=reading.pickups_real,
        pickups_bottom=reading.pickups_bottom,
        pickups_middle=reading.pickups_middle,
        pickups_top=reading.pickups_top,
        outcome=outcome,
        explained=None,
    )


async def _judge(
    judge_run: JudgeRun,
    record: RunRecord,
    run_set: RunSet,
    station: facts.StationFacts,
    *,
    stop_at: datetime.datetime | None,
    now: Clock,
) -> None:
    """Judge one saved run, stopped when the hour's runs would be; never raises.

    The answer is committed before this starts, so a slow or failed judge never touches
    it. A run whose judges
    are stopped or fail has no row yet: the job's last step catches it up.
    """
    seconds_left = None if stop_at is None else max((stop_at - now()).total_seconds(), 0.0)
    stop = asyncio.timeout(seconds_left)
    try:
        async with stop:
            await judge_run(record, run_set, station)
    except Exception as error:  # noqa: BLE001 - failed judges never touch the answer or the other stations
        if stop.expired():
            logger.warning("station_judges_stopped", agent_run_id=str(record.agent_run_id))
        else:
            log_failure("station_judges_failed", error, agent_run_id=str(record.agent_run_id))


def _failed_record(
    agent_run_id: uuid.UUID,
    model: str,
    started_at: datetime.datetime,
    error: str,
    now: Clock,
    settings: dict[str, Any] | None,
) -> RunRecord:
    """The record of a run that gave no answer and has nothing else worth saving."""
    return RunRecord(
        agent_run_id=agent_run_id,
        task=TASK_NAME,
        model=model,
        prompt_version=PROMPT_VERSION,
        started_at=started_at,
        finished_at=now(),
        turns=0,
        status="failed",
        answer=None,
        error=error,
        input_tokens=0,
        output_tokens=0,
        cost_usd=0.0,
        messages=[],
        tool_calls=[],
        settings=settings,
    )


async def _run_station(
    station: facts.StationFacts,
    tools: Tools,
    now: Clock,
    stop_at: datetime.datetime | None,
) -> RunRecord:
    """One station's agent run; never raises. A crash or the job's stop is a failed run."""
    agent_run_id = uuid.uuid4()
    started_at = now()
    # None until the run's task is built: a station whose task can't be built has none.
    settings: dict[str, Any] | None = None
    seconds_left = None if stop_at is None else max((stop_at - now()).total_seconds(), 0.0)
    stop = asyncio.timeout(seconds_left)
    try:
        async with stop:
            task = tools.task(station)
            search = tools.search_for(station.clock)
            settings = run_settings(task, tools.model, search)
            return await run_task(
                task,
                agent_run_id=agent_run_id,
                model=tools.model,
                # Every query of this run reads "now" as the clock t, through the cut views.
                queries=ClockedQueries(tools.queries, station.clock),
                search=search,
                clock=now,
            )
    except Exception as error:  # noqa: BLE001 - one station's failure must not stop the others; it gets the fallback
        if stop.expired():
            logger.warning("station_run_stopped", station_id=station.station_id)
            why = "Stopped with the job at 35 past."
        else:
            log_failure("station_run_crashed", error, station_id=station.station_id)
            why = f"The run crashed ({type(error).__name__})."
        return _failed_record(agent_run_id, tools.model.name, started_at, why, now, settings)


def _explained(move: station_answer.Move) -> tables.Explained:
    """Whether the agent found the anomaly's cause: not for a fallback, nor an `unexplained` report.

    The task asks for the anomaly's finding as the first report.
    """
    found = move.source == tables.DecisionSource.AGENT and bool(move.reports)
    if found and move.reports[0].kind != "unexplained":
        return tables.Explained.EXPLAINED
    return tables.Explained.NOT_EXPLAINED


async def _save_answer(
    sessions: Sessions,
    hour_id: uuid.UUID,
    station: facts.StationFacts,
    record: RunRecord,
    run_set: RunSet,
    now: Clock,
    build_task: Callable[[facts.StationFacts], StationTask],
) -> str:
    """Save the run, its decision (the agent's, or the fallback) and the anomaly's outcome, together."""
    answer = record.answer
    if record.status == tables.AgentRunStatus.OK and answer is not None:
        move = station_answer.final_move(
            station, build_task(station).answer_type.model_validate(answer)
        )
    else:
        move = station_answer.fallback_move(station)
    async with sessions.begin() as session:
        store.add_run(
            session,
            record,
            station_id=station.station_id,
            run_kind=run_set.run_kind,
            label=run_set.label,
            clock=station.clock,
        )
        await session.flush()
        session.add(
            tables.StationDecision(
                hour_id=hour_id,
                clock=station.clock,
                station_id=station.station_id,
                source=move.source,
                agent_run_id=record.agent_run_id,
                on_need_list=station.on_need_list,
                anomaly_fired=station.anomaly_fired,
                decision=move.decision,
                direction=move.direction,
                bikes_needed=move.bikes_needed,
                by_when=move.by_when,
                deadline_ts=station_answer.deadline_of(station, move.by_when),
                reason=store.storable(move.reason),
                reports=store.storable([report.model_dump() for report in move.reports]),
                note_for_next_run=store.storable(move.note_for_next_run),
                saved_at=now(),
            )
        )
        if station.anomaly_fired:
            await session.execute(
                sqlalchemy.update(tables.Anomaly)
                .where(
                    tables.Anomaly.hour_id == hour_id,
                    tables.Anomaly.station_id == station.station_id,
                )
                .values(explained=_explained(move))
            )
    return move.source


async def _station_task(
    sessions: Sessions,
    hour_id: uuid.UUID,
    station: facts.StationFacts,
    tools: Tools,
    run_set: RunSet,
    now: Clock,
    stop_at: datetime.datetime | None,
) -> tuple[str, float, RunRecord | None]:
    """One station: run the agent, then save its answer. Never raises.

    Gives where the saved move came from, the cost, and the run when the judges can read it.

    If the full record can't be saved, a bare failed run and the fallback are saved instead.
    """
    record = await _run_station(station, tools, now, stop_at)
    try:
        source = await _save_answer(sessions, hour_id, station, record, run_set, now, tools.task)
    except Exception as error:  # noqa: BLE001 - one station's failure must not stop the others
        log_failure("station_save_failed", error, station_id=station.station_id)
        bare = _failed_record(
            record.agent_run_id,
            record.model,
            record.started_at,
            "The run could not be saved.",
            now,
            record.settings,
        )
        try:
            source = await _save_answer(sessions, hour_id, station, bare, run_set, now, tools.task)
        except Exception as again:  # noqa: BLE001 - reported instead of cancelling the others
            log_failure("station_not_saved", again, station_id=station.station_id)
            return "unsaved", record.cost_usd, None
    judged = record if source == tables.DecisionSource.AGENT else None
    return source, record.cost_usd, judged


def _no_run_decision(
    hour_id: uuid.UUID, clock: datetime.datetime, station_id: int, on_need_list: bool, now: Clock
) -> tables.StationDecision:
    """The decision of a station sent for an anomaly that could not be run: no move, no answer."""
    return tables.StationDecision(
        hour_id=hour_id,
        clock=clock,
        station_id=station_id,
        source=tables.DecisionSource.FALLBACK,
        agent_run_id=None,
        on_need_list=on_need_list,
        anomaly_fired=True,
        decision=None,
        direction=None,
        bikes_needed=0,
        by_when=None,
        deadline_ts=None,
        reason="No run: the station had no bike count or no forecast at this hour.",
        reports=[],
        saved_at=now(),
    )


def _steps_json(station: facts.StationFacts | None, need: needs.Need) -> list[dict] | None:
    """The need row's per-step facts: the context's steps when built, else just the chances."""
    if station is not None:
        return [step.model_dump(mode="json") for step in station.steps]
    return [step.model_dump(mode="json") for step in need.steps] or None


@dataclasses.dataclass(frozen=True)
class _Inputs:
    """Everything the hour reads from the database, read once."""

    rows: dict[tuple[int, datetime.datetime], StationHour]
    levels: inputs.RunLevels
    run_3h: tables.ForecastRun | None
    levels_3h: inputs.RunLevels | None
    levels_4h: inputs.RunLevels | None
    places: dict[int, inputs.Place]
    last_trip: dict[int, int]
    weather: dict[int, list[inputs.WeatherStep]]
    usual: context.Usual
    calendar: context.Calendar


@dataclasses.dataclass(frozen=True)
class _Lists:
    """What code worked out for the hour: every station's need, the ranks, and the anomalies."""

    worked: dict[int, needs.Need]
    rank: dict[int, int]
    readings: dict[int, tuple[anomaly.Reading, anomaly.Outcome]]

    @property
    def sent(self) -> list[int]:
        """The stations whose anomaly goes to the agent."""
        return [station for station, (_, outcome) in self.readings.items() if outcome == "sent"]

    @property
    def to_run(self) -> list[int]:
        """The stations on either list, in the station list's order."""
        sent = set(self.sent)
        return [station for station in self.worked if station in self.rank or station in sent]


async def _read_inputs(
    sessions: Sessions,
    ids: list[int],
    clock: datetime.datetime,
    run: tables.ForecastRun,
    run_set: RunSet,
) -> _Inputs:
    """Read the counts, the three forecast runs, and the context's other facts."""
    async with sessions() as session:
        run_3h = await inputs.forecast_run(session, clock - 3 * HOUR, live_only=run_set.live)
        run_4h = await inputs.forecast_run(session, clock - 4 * HOUR, live_only=run_set.live)
        return _Inputs(
            rows=await inputs.hourly_rows(session, ids, [clock - back * HOUR for back in range(4)]),
            levels=await inputs.forecast_levels(session, run.forecast_run_id, ids),
            run_3h=run_3h,
            levels_3h=(
                await inputs.forecast_levels(session, run_3h.forecast_run_id, ids)
                if run_3h
                else None
            ),
            levels_4h=(
                await inputs.forecast_levels(session, run_4h.forecast_run_id, ids)
                if run_4h
                else None
            ),
            places=await inputs.station_places(session, ids),
            last_trip=await inputs.hours_since_last_trip(session, ids, clock),
            weather=await inputs.weather_ahead(session, ids, clock),
            usual=await readers.usual_hours(session, ids, clock),
            calendar=await readers.calendar_hours(
                session, [clock + step * HOUR for step in range(-2, 4)]
            ),
        )


def _work_out_lists(
    ids: list[int], clock: datetime.datetime, read: _Inputs, chosen: settings.JobSettings
) -> _Lists:
    """Both lists: every station's need with the top ones ranked, and where an anomaly fired."""
    worked = {
        station: needs.work_out(
            inputs.station_now(station, read.rows.get((station, clock)), read.levels),
            threshold=chosen.need_list.threshold,
        )
        for station in ids
    }
    listed = needs.need_list(list(worked.values()), order=chosen.need_list.order)
    readings: dict[int, tuple[anomaly.Reading, anomaly.Outcome]] = {}
    for station in ids:
        now_reading = anomaly.read(inputs.trigger_window(station, clock, read.rows, read.levels_3h))
        before = anomaly.read(
            inputs.trigger_window(station, clock - HOUR, read.rows, read.levels_4h)
        )
        outcome = anomaly.outcome(now_reading, before=before)
        if outcome is not None:
            readings[station] = (now_reading, outcome)
    return _Lists(
        worked=worked,
        rank={need.station_id: number for number, need in enumerate(listed, start=1)},
        readings=readings,
    )


async def _build_facts(
    sessions: Sessions,
    clock: datetime.datetime,
    read: _Inputs,
    lists: _Lists,
    run_set: RunSet,
) -> dict[int, facts.StationFacts]:
    """Each run's context. A station with no count or no forecast at t gets none: it can't run."""
    built: dict[int, facts.StationFacts] = {}
    sent = set(lists.sent)
    async with sessions() as session:
        for station in lists.to_run:
            need = lists.worked[station]
            row = read.rows.get((station, clock))
            if need.skipped is not None or row is None:
                continue
            fired = None
            kind = lists.readings[station][0].kind if station in sent else None
            if kind is not None and read.levels_3h is not None:
                fired = context.anomaly_facts(
                    kind=kind,
                    station_id=station,
                    clock=clock,
                    rows=read.rows,
                    levels_made_3h_before=read.levels_3h,
                    usual=read.usual,
                    calendar=read.calendar,
                )
            built[station] = context.station_facts(
                clock=clock,
                station_id=station,
                place=read.places.get(station),
                row=row,
                need=need,
                on_need_list=station in lists.rank,
                levels=read.levels,
                usual=read.usual,
                calendar=read.calendar,
                hours_since_last_trip=read.last_trip.get(station),
                weather=read.weather.get(station, []),
                earlier=await _earlier_answers(session, station, clock, run_set),
                anomaly=fired,
            )
    return built


def _state_of(row: StationHour | None) -> dict[str, Any] | None:
    """A skipped station's flags, from its count row if it has one."""
    if row is None:
        return None
    return {
        "renting": row.is_renting,
        "returning": row.is_returning,
        "installed": row.is_installed,
        "dead": row.is_dead,
    }


async def _save_lists(
    sessions: Sessions,
    hour_id: uuid.UUID,
    clock: datetime.datetime,
    read: _Inputs,
    lists: _Lists,
    built: dict[int, facts.StationFacts],
    chosen: settings.JobSettings,
    now: Clock,
) -> None:
    """Save both lists, and a no-run decision for each anomaly station that can't run."""
    cannot_run = [station for station in lists.to_run if station not in built]
    async with sessions.begin() as session:
        for station, need in lists.worked.items():
            if station not in lists.rank and need.skipped is None:
                continue
            session.add(
                _need_row(
                    hour_id,
                    clock,
                    need,
                    lists.rank.get(station),
                    place.name if (place := read.places.get(station)) else None,
                    built[station].state.model_dump()
                    if station in built
                    else _state_of(read.rows.get((station, clock))),
                    _steps_json(built.get(station), need),
                    chosen.need_list,
                )
            )
        if read.run_3h is not None:
            for station, (reading, outcome) in lists.readings.items():
                session.add(
                    _anomaly_row(
                        hour_id, clock, station, reading, outcome, read.run_3h.forecast_run_id
                    )
                )
        for station in cannot_run:
            session.add(_no_run_decision(hour_id, clock, station, station in lists.rank, now))
        await session.flush()
        if cannot_run:
            await session.execute(
                sqlalchemy.update(tables.Anomaly)
                .where(
                    tables.Anomaly.hour_id == hour_id,
                    tables.Anomaly.station_id.in_(cannot_run),
                )
                .values(explained=tables.Explained.NOT_EXPLAINED)
            )


async def run_hour(
    clock: datetime.datetime,
    *,
    stations: Sequence[int],
    sessions: Sessions,
    tools: Tools,
    run_set: RunSet,
    now: Clock,
    wait: bool,
) -> HourSummary:
    """Run the whole hour for clock t and save it; see the module docstring.

    `wait` is for live runs: look for the forecast every 15 seconds until 25 past
    and stop agent runs at 35 past. A replay looks once and has no stop. A
    failure before the runs start saves the hour as missed, with why, and raises.
    A live hour already finished is left as it is; a replayed one is replaced.
    """
    if clock != readers.last_hour_end(clock):
        raise ValueError("the clock must be a whole hour, in UTC")
    if run_set.live and await _finished(sessions, clock):
        logger.info("agent_hour_already_finished", clock=clock.isoformat())
        return HourSummary(clock, tables.HourStatus.OK, [], [], {}, 0.0)
    chosen = await asyncio.to_thread(settings.job_settings)
    ids = list(stations)
    hour_id = await _open_hour(sessions, clock, run_set, now)
    try:
        run = await _wait_for_forecast(sessions, clock, run_set, now, wait)
        if run is None:
            why = "No forecast made at this hour arrived in time."
            await _close_hour(sessions, hour_id, tables.HourStatus.MISSED, now, why=why)
            logger.warning("agent_hour_missed", clock=clock.isoformat(), why=why)
            return HourSummary(clock, tables.HourStatus.MISSED, [], [], {}, 0.0)
        read = await _read_inputs(sessions, ids, clock, run, run_set)
        lists = _work_out_lists(ids, clock, read, chosen)
        built = await _build_facts(sessions, clock, read, lists, run_set)
        await _save_lists(sessions, hour_id, clock, read, lists, built, chosen, now)
    except Exception as error:
        why = f"The job failed before the station runs ({type(error).__name__})."
        await _close_hour(sessions, hour_id, tables.HourStatus.MISSED, now, why=why)
        raise

    stop_at = clock + STOP_RUNS_AFTER if wait else None
    backend = tools.search_for
    tools = dataclasses.replace(
        tools, search_for=lambda at: LimitedSearch(backend(at), chosen.web_search)
    )
    async with asyncio.TaskGroup() as group:
        running = {
            station: group.create_task(
                _station_task(sessions, hour_id, facts_of, tools, run_set, now, stop_at)
            )
            for station, facts_of in built.items()
        }
    results = {station: task.result() for station, task in running.items()}
    await _close_hour(
        sessions, hour_id, tables.HourStatus.OK, now, forecast_run_id=run.forecast_run_id
    )
    summary = HourSummary(
        clock=clock,
        status=tables.HourStatus.OK,
        listed=list(lists.rank),
        anomalies_sent=lists.sent,
        runs={station: source for station, (source, _, _) in results.items()},
        cost_usd=sum(cost for _, cost, _ in results.values()),
    )
    logger.info(
        "agent_hour_finished",
        clock=clock.isoformat(),
        listed=summary.listed,
        anomalies_sent=summary.anomalies_sent,
        runs=summary.runs,
        cost_usd=round(summary.cost_usd, 4),
    )
    # After the hour is closed: a pod stopped while the judges run leaves a finished hour,
    # which its replacement doesn't run, and pay for, again.
    if tools.judge_run is not None:
        async with asyncio.TaskGroup() as group:
            for station, (_, _, record) in results.items():
                if record is not None:
                    group.create_task(
                        _judge(
                            tools.judge_run,
                            record,
                            run_set,
                            built[station],
                            stop_at=stop_at,
                            now=now,
                        )
                    )
    return summary
