/** A run's trace as one flat list of steps, in order, for the step list and the keyboard. */
import type { CodeNote, ModelTurn, ToolStep, Trace } from "../api.ts";
import { duration } from "../time.ts";

export type StepItem =
  | { id: "instructions"; kind: "instructions"; title: string; preview: string }
  | { id: "context"; kind: "context"; title: string; preview: string }
  | { id: "tools"; kind: "tools"; title: string; preview: string }
  | { id: string; kind: "turn"; title: string; preview: string; turn: ModelTurn }
  | { id: string; kind: "call"; title: string; preview: string; call: ToolStep; bad: boolean }
  | { id: string; kind: "note"; title: string; preview: string; note: CodeNote }
  | { id: "decision"; kind: "decision"; title: string; preview: string };

/** The labels a call's output carries, shortened: "q3", "w11 to w20". */
export function labelsOf(call: ToolStep): string {
  const ids = call.result_ids;
  if (ids.length === 0) return "";
  if (ids.length === 1) return ids[0] ?? "";
  return `${ids[0]} to ${ids[ids.length - 1]}`;
}

/** A tool call's name in the step list. */
export function callTitle(call: ToolStep): string {
  if (call.tool === "submit_decision") return call.ok ? "Answer accepted" : "Answer refused";
  const labels = labelsOf(call);
  return labels ? `${call.tool}, ${labels}` : call.tool;
}

/** The small numbers at the end of a call's row: time and rows or pages. */
export function callMeta(call: ToolStep): string {
  const parts: string[] = [];
  if (call.tool === "query_data" && call.row_count !== null) {
    parts.push(call.row_count === 1 ? "1 row" : `${call.row_count} rows`);
  }
  if (call.tool === "web_search" && call.row_count !== null) parts.push(`${call.row_count} pages`);
  if (call.duration_ms !== null && call.tool !== "submit_decision") {
    parts.push(duration(call.duration_ms));
  }
  return parts.join(", ");
}

function firstLine(text: string): string {
  return text.trim().split("\n")[0] ?? "";
}

/** Every step of `trace`, in the order the run went. */
export function stepsOf(trace: Trace): StepItem[] {
  const items: StepItem[] = [
    {
      id: "instructions",
      kind: "instructions",
      title: "Instructions",
      preview: "The system prompt",
    },
    { id: "context", kind: "context", title: "Context", preview: "The facts code gave the agent" },
    {
      id: "tools",
      kind: "tools",
      title: "Settings and tools",
      preview: "What the model could call",
    },
  ];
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
    items.push({
      id: `turn-${step.number}`,
      kind: "turn",
      title: `Turn ${step.number}`,
      preview: firstLine(step.thinking || step.text),
      turn: step,
    });
    for (const call of step.tools) {
      items.push({
        id: `call-${call.seq}`,
        kind: "call",
        title: callTitle(call),
        preview: call.objective ?? "",
        call,
        bad: !call.ok,
      });
    }
  }
  items.push({
    id: "decision",
    kind: "decision",
    title: "Saved decision",
    preview:
      trace.decision?.source === "fallback" ? "Code's move, as a fallback" : "What was saved",
  });
  return items;
}
