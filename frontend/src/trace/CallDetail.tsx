import { useEffect, useRef, useState } from "react";
import type { ToolStep } from "../api.ts";
import { FoldBlock, FoldText, Json, Seen } from "./bits.tsx";
import { callMeta, callTitle } from "./steps.ts";

type Row = unknown[];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

const FIRST_ROWS = 25;

/** A query's rows as a quiet table; the first rows show, the rest one click away. */
function RowsTable({ columns, rows }: { columns: string[]; rows: Row[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, FIRST_ROWS);
  if (rows.length === 0) return <p className="footnote">The query returned no rows.</p>;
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
        <button type="button" className="fold-toggle" onClick={() => setAll(!all)}>
          {all ? "Show the first rows only" : `Show all ${rows.length} rows`}
        </button>
      )}
    </>
  );
}

/** A query_data call: the SQL, the query as it really ran, and the rows. */
function QueryDetail({ call }: { call: ToolStep }) {
  const result = isRecord(call.result) ? call.result : {};
  const sql = text(call.arguments.query);
  const ran = text(result.query_as_run);
  const columns = Array.isArray(result.columns) ? result.columns.map(text) : [];
  const rows = Array.isArray(result.rows) ? result.rows.filter(Array.isArray) : [];
  return (
    <>
      <h4>Query</h4>
      <pre className="code">{sql}</pre>
      {ran && ran !== sql && (
        <>
          <h4>As it ran, with the time written out</h4>
          <pre className="code">{ran}</pre>
        </>
      )}
      {typeof result.note === "string" && (
        <p className="footnote">Note to the model: {result.note}</p>
      )}
      {call.ok && (
        <>
          <h4>Rows</h4>
          <RowsTable columns={columns} rows={rows} />
        </>
      )}
    </>
  );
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

/** A web_search call: the search, then each page with its label and the passages found. */
function SearchDetail({ call, cite }: { call: ToolStep; cite: string | null }) {
  const pages = pagesOf(call.result);
  const marked = useRef<HTMLLIElement>(null);
  useEffect(() => {
    marked.current?.scrollIntoView({ block: "center" });
  }, []);
  const notices =
    isRecord(call.result) && Array.isArray(call.result.notices) ? call.result.notices : [];
  return (
    <>
      <h4>Search</h4>
      <pre className="code">{text(call.arguments.query)}</pre>
      {notices.length > 0 && (
        <p className="footnote">Notes to the model: {notices.map(text).join(" ")}</p>
      )}
      {call.ok && (
        <>
          <h4>Pages</h4>
          <ol className="results">
            {pages.map((page) => (
              <li
                key={page.id}
                className="result"
                data-cited={page.id === cite}
                ref={page.id === cite ? marked : undefined}
              >
                <span className="cite">{page.id}</span>{" "}
                <h5 style={{ display: "inline" }}>{page.title || "Untitled page"}</h5>
                <div className="url">
                  <a href={page.url} target="_blank" rel="noopener noreferrer">
                    {page.url}
                  </a>
                  {page.publishedDate
                    ? `, published ${page.publishedDate.slice(0, 10)}`
                    : ", no date given"}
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
      )}
    </>
  );
}

/** A submit_decision call: every field the agent sent, and whether code accepted it. */
function AnswerDetail({ call }: { call: ToolStep }) {
  const move = isRecord(call.arguments.move) ? call.arguments.move : {};
  const reports = Array.isArray(call.arguments.reports)
    ? call.arguments.reports.filter(isRecord)
    : [];
  const show = (value: unknown) => (value === null || value === undefined ? "null" : text(value));
  return (
    <>
      <h4>Move</h4>
      <dl className="fields">
        <dt>Decision</dt>
        <dd>{show(move.decision)}</dd>
        <dt>Direction</dt>
        <dd>{show(move.direction)}</dd>
        <dt>Bikes needed</dt>
        <dd>{show(move.bikes_needed)}</dd>
        <dt>By when</dt>
        <dd>{show(move.by_when)}</dd>
        <dt>Reason</dt>
        <dd>{show(move.reason)}</dd>
      </dl>
      <h4>Reports</h4>
      {reports.length === 0 ? (
        <p className="footnote">No reports.</p>
      ) : (
        reports.map((report, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: reports keep the agent's order
          <dl key={index} className="fields" style={{ marginBottom: 14 }}>
            <dt>Kind</dt>
            <dd>{show(report.kind)}</dd>
            <dt>Faulty bikes</dt>
            <dd>{show(report.faulty_bikes_count)}</dd>
            <dt>Reason</dt>
            <dd>{show(report.reason)}</dd>
          </dl>
        ))
      )}
    </>
  );
}

/** One tool call in full: what it was for, what went in, what came out. */
export function CallDetail({ call, cite }: { call: ToolStep; cite: string | null }) {
  const [raw, setRaw] = useState(false);
  const meta = callMeta(call);
  return (
    <>
      <h3>{callTitle(call)}</h3>
      <p className="footnote">
        Tool {call.tool}, call {call.seq} of the run{meta ? `, ${meta}` : ""}
      </p>
      {call.objective && (
        <>
          <h4>Objective</h4>
          <p className="objective">{call.objective}</p>
        </>
      )}
      {call.tool === "submit_decision" &&
        (call.ok ? (
          <p className="ok-box">Code checked this answer and accepted it. The run ended here.</p>
        ) : null)}
      {!call.ok && call.error && (
        <>
          <h4>{call.tool === "submit_decision" ? "Refused, and the model was told" : "Error"}</h4>
          <div className="error-box">{call.error}</div>
        </>
      )}
      <h4>
        Input and output
        <span className="raw-switch">
          <button type="button" aria-pressed={!raw} onClick={() => setRaw(false)}>
            Readable
          </button>
          <button type="button" aria-pressed={raw} onClick={() => setRaw(true)}>
            Exactly what the model got
          </button>
        </span>
      </h4>
      {raw ? (
        call.seen === null ? (
          <p className="footnote">The conversation holds no reply to this call.</p>
        ) : (
          <Seen text={call.seen} />
        )
      ) : (
        <>
          {call.tool === "query_data" && <QueryDetail call={call} />}
          {call.tool === "web_search" && <SearchDetail call={call} cite={cite} />}
          {call.tool === "submit_decision" && <AnswerDetail call={call} />}
          {!["query_data", "web_search", "submit_decision"].includes(call.tool) && (
            <Json value={call.result} />
          )}
        </>
      )}
      <FoldBlock label="the arguments as JSON">
        <Json value={call.arguments} />
      </FoldBlock>
    </>
  );
}
