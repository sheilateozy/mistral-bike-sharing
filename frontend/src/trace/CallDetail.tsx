import { useEffect, useRef, useState } from "react";
import type { ToolStep, Trace } from "../api.ts";
import { AnswerParts } from "./AnswerParts.tsx";
import { FoldText, Json } from "./bits.tsx";
import { callMeta, callTitle } from "./steps.ts";
import { isRecord, text } from "./values.ts";

type Row = unknown[];

const FIRST_ROWS = 25;

/** A query's rows as a quiet table; the first rows show, the rest one click away. */
function RowsTable({ columns, rows }: { columns: string[]; rows: Row[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, FIRST_ROWS);
  if (rows.length === 0) return <p className="quiet">No rows.</p>;
  return (
    <>
      <div className="table-wrap">
        <table className="rows">
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column} scope="col">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: rows are fixed and never reorder
              <tr key={index}>
                {row.map((cell, column) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: columns are fixed
                  <td key={column} title={text(cell)}>
                    {text(cell)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > FIRST_ROWS && (
        <button type="button" className="link" onClick={() => setAll(!all)}>
          {all ? "Show the first rows only" : `Show all ${rows.length} rows`}
        </button>
      )}
    </>
  );
}

/** A query_data call's input: the query once, as it ran, and the model's own text on request. */
function QueryInput({ call }: { call: ToolStep }) {
  const [written, setWritten] = useState(false);
  const result = isRecord(call.result) ? call.result : {};
  const sql = text(call.arguments.query);
  const ran = text(result.query_as_run) || sql;
  return (
    <>
      <pre className="code">{written ? sql : ran}</pre>
      {ran !== sql && (
        <button type="button" className="link" onClick={() => setWritten(!written)}>
          {written ? "As it ran" : "As the model wrote it"}
        </button>
      )}
      {typeof result.note === "string" && <p className="quiet">{result.note}</p>}
    </>
  );
}

function QueryOutput({ call }: { call: ToolStep }) {
  const result = isRecord(call.result) ? call.result : {};
  const columns = Array.isArray(result.columns) ? result.columns.map(text) : [];
  const rows = Array.isArray(result.rows) ? result.rows.filter(Array.isArray) : [];
  return <RowsTable columns={columns} rows={rows} />;
}

interface Page {
  id: string;
  title: string;
  url: string;
  publishedDate: string | null;
  highlights: string[];
}

function pagesOf(result: unknown): Page[] {
  if (!isRecord(result) || !Array.isArray(result.results)) return [];
  return result.results.filter(isRecord).map((page) => ({
    id: text(page.id),
    title: text(page.title),
    url: text(page.url),
    publishedDate: typeof page.publishedDate === "string" ? page.publishedDate : null,
    highlights: Array.isArray(page.highlights) ? page.highlights.map(text) : [],
  }));
}

/** A web_search call's pages, each with its label; a cited page is marked and scrolled to. */
function SearchOutput({ call, cite }: { call: ToolStep; cite: string | null }) {
  const pages = pagesOf(call.result);
  const marked = useRef<HTMLLIElement>(null);
  useEffect(() => {
    marked.current?.scrollIntoView({ block: "nearest" });
  }, []);
  const notices =
    isRecord(call.result) && Array.isArray(call.result.notices) ? call.result.notices : [];
  return (
    <>
      {notices.length > 0 && <p className="quiet">{notices.map(text).join(" ")}</p>}
      <ol className="results">
        {pages.map((page) => (
          <li
            key={page.id}
            className="result"
            data-cited={page.id === cite}
            ref={page.id === cite ? marked : undefined}
          >
            <span className="cite">{page.id}</span> <h5>{page.title || "Untitled page"}</h5>
            <div className="url">
              <a href={page.url} target="_blank" rel="noopener noreferrer">
                {page.url}
              </a>
              {page.publishedDate && `, ${page.publishedDate.slice(0, 10)}`}
            </div>
            {page.highlights.map((highlight, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: passages keep the search's order
              <p key={index} className="highlight">
                <FoldText text={highlight} lines={6} />
              </p>
            ))}
          </li>
        ))}
      </ol>
    </>
  );
}

/** Named fields, skipping empty ones, so nothing reads "null". */
export function Fields({ value }: { value: Record<string, unknown> }) {
  const shown = Object.entries(value).filter(([, v]) => v !== null && v !== undefined && v !== "");
  return (
    <dl className="fields">
      {shown.map(([name, v]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{isRecord(v) || Array.isArray(v) ? <Json value={v} /> : text(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The exact payload: what the model sent, and the text it got back. */
function RawPayload({ call }: { call: ToolStep }) {
  let seen: unknown = call.seen;
  try {
    seen = call.seen === null ? undefined : JSON.parse(call.seen);
  } catch {
    // Not JSON: the text as the model got it.
  }
  return (
    <Json
      value={
        seen === undefined ? { input: call.arguments } : { input: call.arguments, model_got: seen }
      }
    />
  );
}

/** One quiet link that unfolds the exact payload under the readable view, never instead of it. */
export function RawJson({ call }: { call: ToolStep }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="raw">
      <button type="button" className="link" aria-expanded={open} onClick={() => setOpen(!open)}>
        Raw JSON
      </button>
      {open && <RawPayload call={call} />}
    </div>
  );
}

/** A call's input and output, readable, with a failure's error first, then its raw JSON. */
export function CallBody({
  call,
  trace,
  cite,
}: {
  call: ToolStep;
  trace: Trace;
  cite: string | null;
}) {
  // An answer the agent sent reads like the final answer, its refusal on top.
  if (call.answer) {
    return (
      <div className="call-body">
        {!call.ok && call.error && <div className="error-box">Refused: {call.error}</div>}
        <AnswerParts
          decision={call.answer.decision}
          move={call.answer.move}
          proposal={trace.proposal?.move ?? null}
          clock={trace.clock ?? ""}
          reason={call.answer.reason}
          reports={call.answer.reports}
          note={call.answer.note_for_next_run}
          runId={trace.agent_run_id}
        />
        <RawJson call={call} />
      </div>
    );
  }
  return (
    <div className="call-body">
      {!call.ok && call.error && <div className="error-box">{call.error}</div>}
      <h4>Input</h4>
      {call.tool === "query_data" && <QueryInput call={call} />}
      {call.tool === "web_search" && <pre className="code">{text(call.arguments.query)}</pre>}
      {call.tool !== "query_data" && call.tool !== "web_search" && (
        <Fields value={call.arguments} />
      )}
      {call.ok && call.tool !== "submit_decision" && (
        <>
          <h4>Output</h4>
          {call.tool === "query_data" && <QueryOutput call={call} />}
          {call.tool === "web_search" && <SearchOutput call={call} cite={cite} />}
          {call.tool !== "query_data" && call.tool !== "web_search" && <Json value={call.result} />}
        </>
      )}
      <RawJson call={call} />
    </div>
  );
}

/** One tool call as a step: its name, what it was for, then its input and output. */
export function CallDetail({
  call,
  trace,
  cite,
  nested = false,
}: {
  call: ToolStep;
  trace: Trace;
  cite: string | null;
  /** Inside the final answer's cited boxes, where the title sits one level lower. */
  nested?: boolean;
}) {
  const meta = callMeta(call);
  const Title = nested ? "h4" : "h3";
  return (
    <>
      <Title className="call-title" data-bad={!call.ok}>
        {callTitle(call)}
        {meta && <span className="meta">{meta}</span>}
      </Title>
      {call.objective && <p className="objective">{call.objective}</p>}
      <CallBody call={call} trace={trace} cite={cite} />
    </>
  );
}
