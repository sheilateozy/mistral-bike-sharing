import type { Source } from "../api.ts";
import { setView } from "../url.ts";

/** The switch between sources, when the server offers more than one. */
export function TopBar({ sources, current }: { sources: Source[]; current: Source | undefined }) {
  return (
    <header className="topbar">
      {sources.length > 1 && (
        <div className="controls">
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
                    set: null,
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
      )}
    </header>
  );
}
