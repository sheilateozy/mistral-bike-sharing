/** A run's trace as one flat list of steps, in order, for the step list and the keyboard. */
import type { CodeNote, ModelTurn, ToolStep, Trace } from "../api.ts";
import { duration } from "../time.ts";

export type StepItem =
  | { id: "instructions"; kind: "instructions"; title: string; preview: string }
  | { id: "context"; kind: "context"; title: string; preview: string }
  | { id: string; kind: "turn"; title: string; preview: string; turn: ModelTurn }
  | { id: string; kind: "call"; title: string; preview: string; call: ToolStep }
  | { id: string; kind: "note"; title: string; preview: string; note: CodeNote }
  | { id: "answer"; kind: "answer"; title: string; preview: string; call: ToolStep | null };

/** The labels a call's output carries, shortened: "q3", "w11 to w20". */
export function labelsOf(call: ToolStep): string {
  const ids = call.result_ids;
  if (ids.length === 0) return "";
  if (ids.length === 1) return ids[0] ?? "";
  return `${ids[0]} to ${ids[ids.length - 1]}`;
}

/** A tool call's name without its labels: "query_data", "query_data, failed". */
export function callName(call: ToolStep): string {
  if (call.tool === "submit_decision") return call.ok ? call.tool : `${call.tool}, refused`;
  return call.ok ? call.tool : `${call.tool}, failed`;
}

/** A tool call's name with its labels: "query_data [q3]", "web_search [w1 to w10]". */
export function callTitle(call: ToolStep): string {
  const labels = call.ok ? labelsOf(call) : "";
  return labels ? `${call.tool} [${labels}]` : callName(call);
}

/** The small numbers at the right of a call: rows or pages, then time. */
export function callMeta(call: ToolStep): string {
  const parts: string[] = [];
  if (call.tool === "query_data" && call.row_count !== null) {
    parts.push(call.row_count === 1 ? "1 row" : `${call.row_count} rows`);
  }
  if (call.tool === "web_search" && call.row_count !== null) {
    parts.push(call.row_count === 1 ? "1 page" : `${call.row_count} pages`);
  }
  if (call.duration_ms !== null && call.tool !== "submit_decision") {
    parts.push(duration(call.duration_ms));
  }
  return parts.join(", ");
}

function firstLine(text: string): string {
  return text.trim().split("\n")[0] ?? "";
}

/** Every tool call of the run, in order. */
export function callsOf(trace: Trace): ToolStep[] {
  return trace.steps.flatMap((step) => (step.kind === "turn" ? step.tools : []));
}

/** The accepted submit_decision call that ended the run, if there is one. */
export function finalCall(trace: Trace): ToolStep | null {
  return callsOf(trace).find((call) => call.tool === "submit_decision" && call.ok) ?? null;
}

/** Every step of `trace`, in the order the run went, ending with the decision. */
export function stepsOf(trace: Trace): StepItem[] {
  const items: StepItem[] = [
    { id: "instructions", kind: "instructions", title: "Instructions", preview: "" },
    { id: "context", kind: "context", title: "Context", preview: "" },
  ];
  const final = finalCall(trace);
  let notes = 0;
  for (const step of trace.steps) {
    if (step.kind === "note") {
      notes += 1;
      items.push({
        id: `note-${notes}`,
        kind: "note",
        title: "Note from code",
        preview: firstLine(step.text),
        note: step,
      });
      continue;
    }
    // A turn is the word alone: what it thought is one click away.
    items.push({
      id: `turn-${step.number}`,
      kind: "turn",
      title: "Thinking",
      preview: "",
      turn: step,
    });
    for (const call of step.tools) {
      // The accepted answer is the last step, under its own name.
      if (call === final) continue;
      items.push({
        id: `call-${call.seq}`,
        kind: "call",
        title: callTitle(call),
        preview: call.objective ?? "",
        call,
      });
    }
  }
  items.push({
    id: "answer",
    kind: "answer",
    title: "Decision",
    preview: "",
    call: final,
  });
  return items;
}
