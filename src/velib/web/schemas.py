"""What the activity page's API sends: every response body, as Pydantic models.

The frontend's `api.ts` mirrors these types field for field. Times are UTC and
ISO 8601; the page turns them into Paris time. A clock is the hourly job's time
t, the end of the last whole hour, as in `agent.agent_hours`.
"""

import datetime
import enum
import uuid
from typing import Annotated, Any, Literal

import pydantic

from velib.agent import tables
from velib.agent.tables import (
    AgentRunStatus,
    AnomalyKind,
    AnomalyOutcome,
    DecisionSource,
    Direction,
    Explained,
    RunKind,
)

type SourceName = Literal["development", "live"]


class SourceState(enum.StrEnum):
    """Whether the page can read a source.

    `no_agent_tables` is a database the page reached that has no agent tables yet.
    """

    READY = "ready"
    NOT_CONFIGURED = "not_configured"
    UNREACHABLE = "unreachable"
    NO_AGENT_TABLES = "no_agent_tables"


class HourState(enum.StrEnum):
    """Where one clock hour of one run set stands.

    The first three are `agent_hours.status`. `no_record` is an hour with no row
    at all: for the live set, an hour the job left nothing for; for a replay
    set, an hour the replay didn't cover.
    """

    OK = "ok"
    MISSED = "missed"
    RUNNING = "running"
    NO_RECORD = "no_record"


class Display(enum.StrEnum):
    """How a station shows in one hour.

    `card` is a station with something for the operator to read: a move of bikes, a
    report a person acts on, an anomaly sent to the agent, or code's move while its
    run is pending. `checked` is a station that ran and left nothing to read: it shows
    no card. `none` is a station with no run and nothing listed.
    """

    CARD = "card"
    CHECKED = "checked"
    NONE = "none"


class Source(pydantic.BaseModel):
    """One source the page may read, and whether it can right now."""

    name: SourceName
    title: str
    state: SourceState
    # A plain sentence for the reader when the state is not `ready`.
    message: str | None


class Health(pydantic.BaseModel):
    """The server answers."""

    status: Literal["ok"]


class Sources(pydantic.BaseModel):
    """The sources this server offers, in the order the switch shows them."""

    sources: list[Source]


class Station(pydantic.BaseModel):
    """One of the ten stations the job runs on, placed on the map."""

    station_id: int
    name: str
    latitude: float
    longitude: float
    docks: int


class HourMark(pydantic.BaseModel):
    """One clock hour that has a row in a run set."""

    clock: datetime.datetime
    state: HourState


class RunSet(pydantic.BaseModel):
    """The live runs, or one labelled replay set: each is stepped through on its own.

    `last_clock` is where the arrows stop: for the live set the last whole hour
    now, so hours the job left nothing for still show; for a replay its newest
    hour. It is None for a live set with no hour yet. `last_run_at` is the set's
    latest activity, an hour started or a station run saved, so the newest set can
    be listed first. `station_runs` counts its station runs and `prompt_versions`
    lists the agent rules they ran under, so the page can name a set from its data.
    """

    run_kind: RunKind
    label: str | None
    hours: list[HourMark]
    first_clock: datetime.datetime | None
    last_clock: datetime.datetime | None
    last_run_at: datetime.datetime | None
    station_runs: int
    prompt_versions: list[str]


class Overview(pydantic.BaseModel):
    """Everything the page needs before it shows an hour: the stations and the run sets."""

    source: SourceName
    stations: list[Station]
    run_sets: list[RunSet]


class Citation(pydantic.BaseModel):
    """One label a reason cites, and the tool call it points at.

    `seq` is the tool call's place in its run, so the page can open that step;
    None when the run has no such result.
    """

    label: str
    seq: int | None


class Verdict(pydantic.BaseModel):
    """The trace judge on one part of a run: sound or not, and its reasons."""

    sound: bool
    reasons: str


class Fact(pydantic.BaseModel):
    """One fact a reason states, as the grounding judge read it: backed by its source or not."""

    text: str
    supported: bool
    why: str | None


class Passage(pydantic.BaseModel):
    """A stretch of a reason's text, then the labels cited right after it (maybe none).

    `facts` are the judged facts that rest on those labels; None when no judge read the
    run or no fact rests there. With no labels, they are failed facts that cite nothing,
    and the page marks them "no source".
    """

    text: str
    citations: list[Citation]
    facts: list[Fact] | None = None


class ReportKind(pydantic.BaseModel):
    """One kind of report, as the agent's instructions define it."""

    kind: str
    title: str
    meaning: str
    operator_does: str
    # The same as an instruction to the operator, such as "Send technician"; None when
    # there is nothing to do or the report's own reason says what to do.
    what_to_do: str | None
    # True for kinds the operator acts on; False for the anomaly kinds that need nothing.
    needs_action: bool


class Report(pydantic.BaseModel):
    """One thing the agent told the operator about a station."""

    kind: ReportKind
    # The kind and what the operator does, such as "Station fault — Send technician".
    heading: str
    # What the operator does, on its own, such as "Send technician"; None for a kind
    # whose reason says it all. The card sets it beside the kind's badge.
    to_do: str | None
    reason: list[Passage]


class Move(pydantic.BaseModel):
    """A truck move: which way, how many bikes, by when. Zero bikes is no move."""

    direction: Direction | None
    bikes_needed: int
    by_when: str | None


class Proposal(pydantic.BaseModel):
    """Code's own proposal for a station on the need list."""

    rank: int
    move: Move
    # The chance the station fills or empties within 3 hours.
    chance: float


class Anomaly(pydantic.BaseModel):
    """A station whose trips left the forecast's range over the last 3 hours."""

    kind: AnomalyKind
    outcome: AnomalyOutcome
    explained: Explained | None
    trips_real: int
    trips_bottom: float
    trips_middle: float
    trips_top: float


class Decision(pydantic.BaseModel):
    """What was saved for a station in an hour: by the agent, or code's move as a fallback."""

    source: DecisionSource
    decision: tables.Decision | None
    move: Move
    reason: list[Passage]
    reports: list[Report]
    agent_run_id: uuid.UUID | None
    on_need_list: bool
    anomaly_fired: bool
    # The trace judge on the move and on the reports; None when it hasn't read the run
    # (and, for the reports, when an older row judged the run as a whole).
    move_verdict: Verdict | None = None
    reports_verdict: Verdict | None = None


class StationHour(pydantic.BaseModel):
    """One station in one hour: what code listed, what fired, and what was decided."""

    station_id: int
    display: Display
    proposal: Proposal | None
    anomaly: Anomaly | None
    decision: Decision | None


class Hour(pydantic.BaseModel):
    """One clock hour of one run set, with every one of the ten stations."""

    clock: datetime.datetime
    run_kind: RunKind
    label: str | None
    state: HourState
    # Why the hour was missed, or what failed in it.
    why: str | None
    started_at: datetime.datetime | None
    finished_at: datetime.datetime | None
    stations: list[StationHour]
    # Riders the set's advice saves from the day's first hour to the end of this one:
    # the `day_saves_so_far` row in agent.evals, None until it's written.
    day_saves_so_far: float | None


class ToolDefinition(pydantic.BaseModel):
    """A tool the model could call, as the API was given it."""

    name: str
    description: str
    parameters: dict[str, Any]


class RunSettings(pydantic.BaseModel):
    """The settings a run used: its own when it saved them, else the code's as it is now.

    `saved_with_run` is False for runs saved before `agent_runs.settings` existed; the
    page says so. `saved` is the run's own settings exactly as stored, or None.
    """

    saved_with_run: bool
    reasoning_effort: str
    max_turns: int
    lookup_tools: list[ToolDefinition]
    saved: dict[str, Any] | None


class SubmittedAnswer(pydantic.BaseModel):
    """One answer the agent sent with its final tool, accepted or refused, read like a decision.

    `move` is None for a keep, which is sent with an empty move by design: the move is
    code's proposal. Reasons and the note are cut into cited passages.
    """

    decision: tables.Decision | None
    move: Move | None
    reason: list[Passage]
    reports: list[Report]
    note_for_next_run: list[Passage]


class GivenNote(pydantic.BaseModel):
    """The note the run was given, from the station's previous run, as its context holds it.

    `written` is the Paris time of the run that wrote it, as the context says it. Its labels
    point at that earlier run's calls, so the text keeps them as written.
    """

    written: str
    text: str


class ToolStep(pydantic.BaseModel):
    """One tool call of a run: what the model asked for and what it got back.

    `result_ids` are the labels the call's output carries: `q3` for a query, `w1`
    to `w10` for a search. `seen` is the exact text the model was given back.
    """

    seq: int
    tool: str
    arguments: dict[str, Any]
    objective: str | None
    ok: bool
    error: str | None
    row_count: int | None
    duration_ms: int | None
    result_ids: list[str]
    result: Any
    seen: str | None
    # The answer sent, for the final tool only.
    answer: SubmittedAnswer | None = None


class ModelTurn(pydantic.BaseModel):
    """One reply of the model: its thinking, any text, and the tool calls it made."""

    kind: Literal["turn"] = "turn"
    number: int
    thinking: str
    text: str
    tools: list[ToolStep]
    # How long the reply took to come, in seconds; None when the run saved no time for it.
    seconds: float | None = None


class CodeNote(pydantic.BaseModel):
    """A message code sent the model mid-run, such as a nudge to finish."""

    kind: Literal["note"] = "note"
    text: str


type Step = Annotated[ModelTurn | CodeNote, pydantic.Field(discriminator="kind")]


class Trace(pydantic.BaseModel):
    """One agent run, whole: its settings, what it was given, every step, and its result."""

    agent_run_id: uuid.UUID
    station_id: int
    station_name: str | None
    clock: datetime.datetime | None
    run_kind: RunKind
    label: str | None
    task: str
    model: str
    prompt_version: str
    status: AgentRunStatus
    error: str | None
    turns: int
    started_at: datetime.datetime
    finished_at: datetime.datetime | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    settings: RunSettings
    system_prompt: str
    context: str
    steps: list[Step]
    decision: Decision | None
    # What the agent left for the station's next run, as passages; for the engineer only,
    # never on a card. Empty when it left none.
    note_for_next_run: list[Passage]
    # The note this run was given by the station's previous run, if any.
    given_note: GivenNote | None
    # Eval results (grounding, the trace judge) will go here; not built yet.
    # Code's own proposal for this station and hour, when code listed it: what a
    # "keep" kept, and what a "change" changed.
    proposal: Proposal | None
    # The station's nearest runs before and after this one in the same run set.
    previous_run: uuid.UUID | None
    next_run: uuid.UUID | None
    # The clock hours of those runs, so the arrows can name where they go.
    previous_run_clock: datetime.datetime | None
    next_run_clock: datetime.datetime | None
    evals: None = None


# --- The Scores view: one run set's score rows (agent.evals) and the agent's changes ---


class DaySaves(pydantic.BaseModel):
    """One day's riders saved: with the agent's advice, and with code alone."""

    paris_day: datetime.date
    agent: float
    code: float


class Saves(pydantic.BaseModel):
    """Riders saved over the set: the totals, and each day (oldest first).

    `days` is empty when the set has only its period row.
    """

    agent: float
    code: float
    days: list[DaySaves]
    # The box's sentence, such as "The agent saved 6% more riders than the forecast
    # alone."; None when either total is zero or below, and only the bars show.
    result: str | None


class Decided(pydantic.BaseModel):
    """What a judged run decided, as the Scores view's examples say it.

    `proposed` is code's move for the station that hour, None when code listed none;
    `reported` names each report the run filed by its kind's title.
    """

    decision: tables.Decision | None
    move: Move
    proposed: Move | None
    reported: list[str]


class Judged(pydantic.BaseModel):
    """One run the trace judge read: its move's verdict, and its reports' (None on an older row).

    `decided` is None for a run that saved no decision.
    """

    agent_run_id: uuid.UUID
    clock: datetime.datetime
    station_id: int
    move: Verdict
    reports: Verdict | None
    decided: Decided | None = None


class Examples(pydantic.BaseModel):
    """The runs the Scores view shows as examples of each verdict, up to 3 each, in order."""

    move_sound: list[uuid.UUID]
    move_weak: list[uuid.UUID]
    reports_sound: list[uuid.UUID]
    reports_weak: list[uuid.UUID]


class FailedClaim(pydantic.BaseModel):
    """One fact a run stated that its source didn't back, and why."""

    agent_run_id: uuid.UUID
    clock: datetime.datetime
    station_id: int
    text: str
    why: str | None


class Grounded(pydantic.BaseModel):
    """The facts the set's runs stated: how many, how many their sources backed, and the rest."""

    claims: int
    supported: int
    failed: list[FailedClaim]


class AccuracyRow(pydantic.BaseModel):
    """How much more accurate Timestral is than the baseline for one series, 1 to 3 hours ahead.

    Percent; None where no forecast was scored.
    """

    series: Literal["bikes", "pickups", "returns"]
    more_accurate: list[float | None]


class RangedForecast(pydantic.BaseModel):
    """One station's forecast made at `clock` for the next hour, and the real number after it.

    `levels` are the ends of its 90%, 50% and 10% ranges, from the lowest to the highest:
    the 0.05, 0.25, 0.45, 0.55, 0.75 and 0.95 levels.
    """

    station_id: int
    clock: datetime.datetime
    real: int
    levels: list[float] = pydantic.Field(min_length=6, max_length=6)


class SeriesRanges(pydantic.BaseModel):
    """One series' forecasts made 1 hour ahead, from the lowest middle to the highest."""

    series: Literal["bikes", "pickups", "returns"]
    hours: list[RangedForecast]


class ForecastAccuracy(pydantic.BaseModel):
    """Timestral against the baseline over the set's own days."""

    days: int
    # The Paris days the row covers, when it names them.
    first_day: datetime.date | None
    last_day: datetime.date | None
    rows: list[AccuracyRow]
    # None for a row saved before the ranges were.
    ranges: list[SeriesRanges] | None


class Scores(pydantic.BaseModel):
    """Everything the Scores view shows for one run set. A part is None until its rows exist."""

    run_kind: RunKind
    label: str | None
    saves: Saves | None
    sound: list[Judged] | None
    examples: Examples | None
    grounded: Grounded | None
    forecast: ForecastAccuracy | None
