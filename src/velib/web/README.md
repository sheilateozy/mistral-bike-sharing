# Activity page

A read-only web page that shows what the hourly agent did, one hour at a time, and the full trace of every agent run.

- **The hour view is for the operator.** A map of the ten stations and a card for each station the agent ran for: the move (add or remove bikes, how many, by when), the agent's full reason, and each report with what the operator does about it. Anomalies checked with nothing to act on sit behind a count. Every hour says plainly whether it's live or a replay, and a missed hour shows as missed.
- **The trace view is for the engineer.** Click a card to open the run: model and settings, the system prompt, the context, every model turn and tool call (with its objective, input, output, time and errors), and the saved decision. It flags a run where the agent changed code's move. Citations such as `[q1]` and `[w1]` in a reason link to the tool call that backs them.

The server is FastAPI (`src/velib/web/`). The page is React and Vite (`frontend/`). The server serves the built page from `frontend/dist`.

## Run it

1. Build the page once (and again after you change `frontend/`):

   ```bash
   npm --prefix frontend ci && npm --prefix frontend run build
   ```

2. Say which databases to offer, then start the server:

   ```bash
   export WEB_SOURCES='["scratch","live"]'
   export WEB_SCRATCH_DATABASE_URL='postgresql+psycopg://<read-only user>@127.0.0.1:<port>/<db>'
   export WEB_LIVE_DATABASE_URL='postgresql+psycopg://<read-only user>@127.0.0.1:<port>/<db>'
   uv run fastapi run
   ```

3. Open <http://127.0.0.1:8000>.

For work on the page itself, run `uv run fastapi dev` and `npm --prefix frontend run dev` side by side, then open <http://127.0.0.1:5173>. Vite sends `/api` to the server on port 8000.

## Settings

| Variable | What it does |
|---|---|
| `WEB_SOURCES` | The databases the page offers, as a JSON list. The default is `["live"]`, so a hosted build shows live only and has no switch. |
| `WEB_SCRATCH_DATABASE_URL` | The scratch database. Unset means "isn't set up here". |
| `WEB_LIVE_DATABASE_URL` | The live database. Unset means "isn't set up here". |

The settings can also go in `.env`.

## Read-only, always

Every connection opens with `default_transaction_read_only=on` and a 10-second `statement_timeout`, so the page can't write and can't run a long query, whatever role it connects as. Use a read-only role anyway. A database the page can't reach, or one with no agent tables yet, shows as a plain message, not an error page.

## Links

The address bar holds the view, so any view can be shared:
`?source=scratch&set=replay&label=dev-job-check&hour=2026-12-04T08:00:00Z&run=<agent_run_id>&step=call-4`.
`set` is `live` or `replay`; a replay names its `label`. `hour` is the job's clock in UTC (the end of the last whole hour); the page shows it in Paris time.

The left and right arrow keys step one hour. In the trace, the up and down arrow keys (or `j` and `k`) move between steps, and Escape closes it.

## Not saved with each run

Reasoning effort, the turn limit and the tool definitions aren't saved on `agent_runs` yet. The trace shows them from the code as it is now and marks them with an asterisk.

## Tests

- API: `uv run pytest tests/web`, against a throwaway Postgres.
- Browser: start the server on the scratch database, then `uv run --project e2e_tests pytest e2e_tests --base-url http://127.0.0.1:8000`. They read the replay `dev-job-check` (4 Dec 2026).

## Map

`frontend/src/map/paris.json` is drawn from Paris open data (districts, and the Seine and canals), credited "Ville de Paris, ODbL". `scripts/build_paris_map.py` rebuilds it. No map service or account is needed.
