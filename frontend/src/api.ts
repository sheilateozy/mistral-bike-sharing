/**
 * The activity page's API: the only place that calls the backend.
 * Each type mirrors a model in `src/velib/web/schemas.py`, field for field.
 */

export type SourceName = "development" | "live";
export type SourceState = "ready" | "not_configured" | "unreachable" | "no_agent_tables";
export type HourState = "ok" | "missed" | "running" | "no_record";
export type Display = "card" | "checked" | "none";
export type RunKind = "live" | "replay";
export type Direction = "add_bikes" | "remove_bikes";

/** One source the page may read, and whether it can right now. */
export interface Source {
  name: SourceName;
  title: string;
  state: SourceState;
  message: string | null;
}

/** One of the ten stations, placed on the map. */
export interface Station {
  station_id: number;
  name: string;
  latitude: number;
  longitude: number;
  docks: number;
}

/** One clock hour that has a row in a run set. */
export interface HourMark {
  clock: string;
  state: HourState;
}

/** The live runs, or one labelled replay set. */
export interface RunSet {
  run_kind: RunKind;
  label: string | null;
  hours: HourMark[];
  first_clock: string | null;
  last_clock: string | null;
  /** The set's latest activity: an hour started or a station run saved. */
  last_run_at: string | null;
  /** How many station runs it holds, and the agent rules (prompt versions) they ran under. */
  station_runs: number;
  prompt_versions: string[];
}

/** The stations and every run set of one source. */
export interface Overview {
  source: SourceName;
  stations: Station[];
  run_sets: RunSet[];
}

/** A label a reason cites, and the tool call (`seq`) it points at. */
export interface Citation {
  label: string;
  seq: number | null;
}

/** One fact a reason states, as the grounding judge read it. */
export interface Fact {
  text: string;
  supported: boolean;
  why: string | null;
}

/**
 * A stretch of a reason's text, then the labels cited right after it. `facts` rest on
 * those labels (null when no judge read the run); with no labels, they cite nothing.
 */
export interface Passage {
  text: string;
  citations: Citation[];
  facts: Fact[] | null;
}

/** One kind of report, as the agent's instructions define it. */
export interface ReportKind {
  kind: string;
  title: string;
  meaning: string;
  operator_does: string;
  /** An instruction to the operator; null when the reason itself says what to do. */
  what_to_do: string | null;
  needs_action: boolean;
}

/** One thing the agent told the operator. */
export interface Report {
  kind: ReportKind;
  /** The kind, then what the operator does, such as "Station fault — Send technician". */
  heading: string;
  /** What the operator does on its own, "Send technician"; null when the reason says it. */
  to_do: string | null;
  reason: Passage[];
}

/** A truck move; zero bikes is no move. */
export interface Move {
  direction: Direction | null;
  bikes_needed: number;
  by_when: string | null;
}

/** Code's own proposal for a station on the need list. */
export interface Proposal {
  rank: number;
  move: Move;
  chance: number;
}

/** A station whose trips left the forecast's range. */
export interface Anomaly {
  kind: "quiet" | "surge";
  outcome: "sent" | "held_back";
  explained: "explained" | "not_explained" | null;
  trips_real: number;
  trips_bottom: number;
  trips_middle: number;
  trips_top: number;
}

/** What was saved for a station in an hour. */
export interface Decision {
  source: "agent" | "fallback";
  decision: "keep" | "change" | null;
  move: Move;
  reason: Passage[];
  reports: Report[];
  agent_run_id: string | null;
  on_need_list: boolean;
  anomaly_fired: boolean;
  /** The trace judge on the move and on the reports; null when it hasn't read the run. */
  move_verdict: Verdict | null;
  reports_verdict: Verdict | null;
}

/** One station in one hour. */
export interface StationHour {
  station_id: number;
  display: Display;
  proposal: Proposal | null;
  anomaly: Anomaly | null;
  decision: Decision | null;
}

/** One clock hour of one run set. */
export interface Hour {
  clock: string;
  run_kind: RunKind;
  label: string | null;
  state: HourState;
  why: string | null;
  started_at: string | null;
  finished_at: string | null;
  stations: StationHour[];
  /** Riders the day's advice saves from the day's first hour to the end of this one. */
  day_saves_so_far: number | null;
}

/** A tool the model could call. */
export interface ToolDefinition {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

/** The settings a run used: its own when saved, else the code's as it is now. */
export interface RunSettings {
  saved_with_run: boolean;
  reasoning_effort: string;
  max_turns: number;
  lookup_tools: ToolDefinition[];
  /** The run's own settings exactly as stored; null for runs saved before they were. */
  saved: Record<string, unknown> | null;
}

/** One tool call: what the model asked for and what it got back. */
export interface ToolStep {
  seq: number;
  tool: string;
  arguments: Record<string, unknown>;
  objective: string | null;
  ok: boolean;
  error: string | null;
  row_count: number | null;
  duration_ms: number | null;
  result_ids: string[];
  result: unknown;
  seen: string | null;
  /** The answer sent, for the final tool only, read like a decision. */
  answer: SubmittedAnswer | null;
}

/** One answer the agent sent, accepted or refused; `move` is null for a keep. */
export interface SubmittedAnswer {
  decision: "keep" | "change" | null;
  move: Move | null;
  reason: Passage[];
  reports: Report[];
  note_for_next_run: Passage[];
}

/** The note a run was given by its station's previous run, as its context holds it. */
export interface GivenNote {
  /** The Paris time of the run that wrote it, as the context says it. */
  written: string;
  text: string;
}

/** One reply of the model. */
export interface ModelTurn {
  kind: "turn";
  number: number;
  thinking: string;
  text: string;
  tools: ToolStep[];
  /** How long the reply took, in seconds; null when the run saved no time for it. */
  seconds: number | null;
}

/** A message code sent the model mid-run. */
export interface CodeNote {
  kind: "note";
  text: string;
}

/** One agent run, whole. */
export interface Trace {
  agent_run_id: string;
  station_id: number;
  station_name: string | null;
  clock: string | null;
  run_kind: RunKind;
  label: string | null;
  task: string;
  model: string;
  prompt_version: string;
  status: "ok" | "failed" | "turn_cap";
  error: string | null;
  turns: number;
  started_at: string;
  finished_at: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  settings: RunSettings;
  system_prompt: string;
  context: string;
  steps: (ModelTurn | CodeNote)[];
  decision: Decision | null;
  /** What the agent left for the station's next run, as passages; never shown on a card. */
  note_for_next_run: Passage[];
  /** The note this run was given by the station's previous run. */
  given_note: GivenNote | null;
  /** Code's own proposal for this station and hour, when code listed it. */
  proposal: Proposal | null;
  /** The station's nearest runs before and after this one, in the same run set. */
  previous_run: string | null;
  next_run: string | null;
  /** The clock hours of those runs, so the arrows can name where they go. */
  previous_run_clock: string | null;
  next_run_clock: string | null;
  evals: null;
}

/** An answer from the API that wasn't a success; `message` is safe to show. */
export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function getJson<T>(path: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { headers: { Accept: "application/json" } });
  } catch {
    throw new ApiError(0, "Can't reach the page's server. Is it running?");
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    const detail = typeof body?.detail === "string" ? body.detail : response.statusText;
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

/** The sources this server offers. */
export function getSources(): Promise<{ sources: Source[] }> {
  return getJson("/api/sources");
}

/** A source's stations and run sets. */
export function getOverview(source: SourceName): Promise<Overview> {
  return getJson(`/api/sources/${source}/overview`);
}

/** One hour of the live set (`label` null) or of a replay set. */
export function getHour(source: SourceName, clock: string, label: string | null): Promise<Hour> {
  const query = label === null ? "" : `?label=${encodeURIComponent(label)}`;
  return getJson(`/api/sources/${source}/hours/${encodeURIComponent(clock)}${query}`);
}

/** One run's trace. */
export function getTrace(source: SourceName, runId: string): Promise<Trace> {
  return getJson(`/api/sources/${source}/runs/${encodeURIComponent(runId)}`);
}

// --- The Scores view: one run set's score rows and the agent's changes ---

/** One day's riders saved, with the forecast and agent, and with the forecast alone. */
export interface DaySaves {
  paris_day: string;
  agent: number;
  code: number;
}

/** Riders saved over the set: totals, and each day (oldest first). */
export interface Saves {
  agent: number;
  code: number;
  days: DaySaves[];
  /** The sentence over the bars; null when either total is zero or below, and only the bars show. */
  result: string | null;
}

/** The trace judge on one part of a run. */
export interface Verdict {
  sound: boolean;
  reasons: string;
}

/** What a judged run decided: code's proposal, its move, and the titles of its reports. */
export interface Decided {
  decision: "keep" | "change" | null;
  move: Move;
  proposed: Move | null;
  reported: string[];
}

/** One run the trace judge read: its move's verdict, and its reports' (null on an older row). */
export interface Judged {
  agent_run_id: string;
  clock: string;
  station_id: number;
  move: Verdict;
  reports: Verdict | null;
  /** Null for a run that saved no decision. */
  decided: Decided | null;
}

/** The runs shown as examples of each verdict, up to 3 each, in order. */
export interface Examples {
  move_sound: string[];
  move_weak: string[];
  reports_sound: string[];
  reports_weak: string[];
}

/** One fact a run stated that its source didn't back. */
export interface FailedClaim {
  agent_run_id: string;
  clock: string;
  station_id: number;
  text: string;
  why: string | null;
}

export interface Grounded {
  claims: number;
  supported: number;
  failed: FailedClaim[];
}

/** How much more accurate Timestral is than the baseline, 1 to 3 hours ahead, in percent. */
export interface AccuracyRow {
  series: "bikes" | "pickups" | "returns";
  more_accurate: (number | null)[];
}

/**
 * One station's forecast made at `clock` for the next hour, and the real number after it.
 * `levels` are the ends of its 90%, 50% and 10% ranges, from the lowest to the highest.
 */
export interface RangedForecast {
  station_id: number;
  clock: string;
  real: number;
  levels: [number, number, number, number, number, number];
}

/** One series' forecasts made 1 hour ahead, from the lowest to the highest. */
export interface SeriesRanges {
  series: "bikes" | "pickups" | "returns";
  hours: RangedForecast[];
}

export interface ForecastAccuracy {
  days: number;
  first_day: string | null;
  last_day: string | null;
  rows: AccuracyRow[];
  ranges: SeriesRanges[] | null;
}

/** Everything the Scores view shows; a part is null until its rows exist. */
export interface Scores {
  run_kind: RunKind;
  label: string | null;
  saves: Saves | null;
  sound: Judged[] | null;
  examples: Examples | null;
  grounded: Grounded | null;
  forecast: ForecastAccuracy | null;
}

/** The Scores view of the live set, or of replay set `label`. */
/** The Scores view of a run set, cut to one Paris day ("2026-12-10") when `day` is given. */
export function getScores(
  source: SourceName,
  label: string | null,
  day: string | null,
): Promise<Scores> {
  const params = new URLSearchParams();
  if (label !== null) params.set("label", label);
  if (day !== null) params.set("day", day);
  const query = params.size ? `?${params.toString()}` : "";
  return getJson(`/api/sources/${source}/scores${query}`);
}
