import { useEffect, useRef, useState } from "react";
import type { ToolStep, Trace } from "../lib/api.ts";
import { AnswerParts, NextNote } from "./AnswerParts.tsx";
import { FoldText } from "./bits.tsx";
import { callMeta, callName, labelsOf } from "./steps.ts";
import { isRecord, text } from "./values.ts";

type Row = unknown[];

const FIRST_ROWS = 25;

/** A number with long decimals cut to at most 2 places: 3.107142857 reads 3.11. */
function rounded(value: number): string {
  return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(2)));
}

/** A cell as it reads: numbers (or numbers sent as text) rounded, and empty as null. */
function cellText(cell: unknown): string | null {
  if (cell === null || cell === undefined || cell === "") return null;
  if (typeof cell === "number") return rounded(cell);
  if (typeof cell === "string" && /^-?\d+\.\d{3,}$/.test(cell)) return rounded(Number(cell));
  return text(cell);
}

/** True when every value in the column that isn't empty is a number, or a number sent as text. */
function isNumberColumn(rows: Row[], column: number): boolean {
  const values = rows.map((row) => row[column]).filter((v) => v !== null && v !== undefined);
  return (
    values.length > 0 &&
    values.every(
      (v) => typeof v === "number" || (typeof v === "string" && /^-?\d+(\.\d+)?$/.test(v)),
    )
  );
}

/** A query's rows as a quiet table; the first rows show, the rest one click away. */
function RowsTable({ columns, rows }: { columns: string[]; rows: Row[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, FIRST_ROWS);
  const numeric = columns.map((_, column) => isNumberColumn(rows, column));
  if (rows.length === 0) return <p className="quiet">No rows.</p>;
  return (
    <>
      <div className="table-wrap">
        <table className="rows">
          <thead>
            <tr>
              {columns.map((column, index) => (
                <th key={column} scope="col" data-number={numeric[index]}>
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: rows are fixed and never reorder
              <tr key={index}>
                {row.map((cell, column) => {
                  const shownText = cellText(cell);
                  return (
                    <td
                      // biome-ignore lint/suspicious/noArrayIndexKey: columns are fixed
                      key={column}
                      title={text(cell)}
                      data-number={numeric[column]}
                      data-empty={shownText === null}
                    >
                      {shownText ?? "\u2014"}
                    </td>
                  );
                })}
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

/** A query_data call's input: the query as the model wrote it, the one version shown. */
function QueryInput({ call }: { call: ToolStep }) {
  return (
    <pre className="code">
      <code>{text(call.arguments.query)}</code>
    </pre>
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

/** A call's input, then its output: a failed call's output is its error. */
export function CallBody({
  call,
  trace,
  cite,
}: {
  call: ToolStep;
  trace: Trace;
  cite: string | null;
}) {
  // An answer the agent sent reads like the decision, its refusal on top.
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
          runId={trace.agent_run_id}
        />
        <NextNote note={call.answer.note_for_next_run} runId={trace.agent_run_id} />
      </div>
    );
  }
  const known = call.tool === "query_data" || call.tool === "web_search";
  return (
    <div className="call-body">
      {known && <h4>Input</h4>}
      {call.tool === "query_data" && <QueryInput call={call} />}
      {call.tool === "web_search" && (
        <pre className="code">
          <code>{text(call.arguments.query)}</code>
        </pre>
      )}
      {call.ok && known && (
        <>
          <h4>Output</h4>
          {call.tool === "query_data" && <QueryOutput call={call} />}
          {call.tool === "web_search" && <SearchOutput call={call} cite={cite} />}
        </>
      )}
      {!call.ok && call.error && (
        <>
          {known && <h4>Output</h4>}
          <div className="error-box">{call.error}</div>
        </>
      )}
    </div>
  );
}

/**
 * One tool call: its name and labels, its figures set apart, what it was for, then its
 * input and output. The call's own step and an expanded citation both use it, so the
 * two always read the same.
 */
export function CallDetail({
  call,
  trace,
  cite,
  nested = false,
}: {
  call: ToolStep;
  trace: Trace;
  cite: string | null;
  /**
   * Inside the decision's cited boxes: the title sits one level lower, and drops the
   * labels, which the box's own title already shows.
   */
  nested?: boolean;
}) {
  const meta = callMeta(call);
  // In its own step a call wears its labels as a chip, like the citations that point
  // at it; in a cited box the box's title already shows them.
  const labels = call.ok ? labelsOf(call) : "";
  const Title = nested ? "h4" : "h3";
  return (
    <>
      <Title className="call-title" data-bad={!call.ok}>
        <span className="call-name">{callName(call)}</span>
        {!nested && labels && <span className="cite label-chip">{labels}</span>}
        {meta && <span className="call-figures">{meta}</span>}
      </Title>
      {call.objective && <p className="objective">{call.objective}</p>}
      <CallBody call={call} trace={trace} cite={cite} />
    </>
  );
}
