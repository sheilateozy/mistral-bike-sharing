import type { RunSet, Source } from "../api.ts";
import { setView } from "../url.ts";
import { setName } from "./moves.ts";

/**
 * The development controls, top right: the database switch and, on scratch, the run
 * set picker. A hosted build offers one source, so both disappear.
 */
export function DevControls({
  sources,
  current,
  sets,
  runSet,
}: {
  sources: Source[];
  current: Source | undefined;
  sets: RunSet[];
  runSet: RunSet | undefined;
}) {
  if (sources.length < 2) return null;
  return (
    <div className="dev-controls">
      {runSet?.run_kind === "replay" && sets.length > 0 && (
        <select
          className="picker"
          aria-label="Run set"
          value={runSet.label ?? ""}
          onChange={(event) =>
            setView({
              label: event.target.value,
              hour: null,
              run: null,
              step: null,
              cite: null,
            })
          }
        >
          {sets.map((set) => (
            <option key={set.label ?? "live"} value={set.label ?? ""}>
              {setName(set)}
            </option>
          ))}
        </select>
      )}
      <fieldset className="switch" aria-label="Database">
        {sources.map((source) => (
          <button
            key={source.name}
            type="button"
            aria-pressed={source.name === current?.name}
            data-state={source.state === "ready" ? "up" : "down"}
            title={source.message ?? `Read the ${source.title.toLowerCase()}`}
            onClick={() =>
              setView({
                source: source.name,
                label: null,
                hour: null,
                run: null,
                step: null,
                cite: null,
              })
            }
          >
            {source.name === "scratch" ? "Scratch" : "Live"}
          </button>
        ))}
      </fieldset>
    </div>
  );
}
