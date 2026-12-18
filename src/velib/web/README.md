# Activity page

A read-only web page that shows what the hourly agent did and how well it did it. It has three tabs:

- **Design** is the write-up of the whole system, with the tests behind its design.
- **Agent runs** shows one hour at a time, and the full trace of every agent run (see below).
- **Evaluation scores** shows the whole week on one page: the riders the agent's moves saved, the judges' marks for sound and grounded reasoning, and how accurate Timestral's forecasts were.

The Agent runs tab has two views:

- **The hour view is for the operator.** One laptop screen per hour: a map of the ten stations and a card for each station with a move, a report to act on, or an anomaly the agent looked at, with the move (add or remove bikes, how many, by when, or no move), the agent's reason, and each report with what to do about it. A card and its map dot share a marker: the move's colour, and the station's rank on the hour's need list. A run that failed shows as a card with no move. A listed station whose run hasn't answered yet shows as a pending card. A click on a card shows more of its text. A missed hour shows as missed. Above the map, a running total shows the riders saved from the week's first day to the end of this hour.
- **The trace view is for the engineer.** Click a card's "View trace" to open the run: model, effort, turns, run time and cost on top; then the instructions, the context, each thinking turn and tool call (its objective, input, output, time and errors), and the final answer. Citations such as `[q1]` and `[w1]` in a reason open the cited call's box under the final answer. The left and right arrow keys step to the same station's other runs.

The server is FastAPI (`src/velib/web/`). The page is React and Vite (`frontend/`). The server serves the built page from `frontend/dist`.

## Run it

1. Build the page once (and again after you change `frontend/`):

   ```bash
   npm --prefix frontend ci && npm --prefix frontend run build
   ```

2. Say which weeks to offer, then start the server:

   ```bash
   export WEB_SOURCES='["development","live"]'
   export WEB_DEVELOPMENT_DATABASE_URL='postgresql+psycopg://<read-only user>@127.0.0.1:<port>/<db>'
   export WEB_LIVE_DATABASE_URL='postgresql+psycopg://<read-only user>@127.0.0.1:<port>/<db>'
   uv run fastapi run
   ```

3. Open <http://127.0.0.1:8000>.

For work on the page itself, run `uv run fastapi dev` and `npm --prefix frontend run dev` side by side, then open <http://127.0.0.1:5173>. Vite sends `/api` to the server on port 8000.

## Settings

| Variable | What it does |
|---|---|
| `WEB_SOURCES` | The weeks the page offers, as a JSON list. The default is `["live"]`. With one week there is no switch. The cloud service offers both weeks (`infra/web.tf`). |
| `WEB_DEVELOPMENT_DATABASE_URL` | The database the development week (5 to 11 December) is read from: its replay sets. Unset means "isn't set up here". |
| `WEB_LIVE_DATABASE_URL` | The database the live week (12 to 18 December) is read from: the live job's runs, and the past sets (see below). Unset means "isn't set up here". |
| `WEB_DATABASE_HOST`, `WEB_DATABASE_PORT`, `WEB_DATABASE_NAME`, `WEB_DATABASE_USER`, `WEB_DATABASE_PASSWORD` | Instead of the URLs: one database named by its parts, which every week without a URL of its own reads. The password comes alone, so in the cloud it comes straight from Secret Manager and sits in no plain variable. All four (the port defaults to 5432) or none. |
| `WEB_FRONTEND_BUILD` | Where the built page is. The default is `frontend/dist`; the image sets its own. Read from the environment only, not from `.env`. |

The two URLs may be the same database, as in the cloud: whatever database each reads, the run kind and label keep the weeks apart (`tab_run_sets.py`, with the `past-` prefix in `velib/shared/run_sets.py`). The live week shows the whole assignment week: the live job's runs, which started on 17 December at 15:00 Paris time, and the past sets, the week's earlier hours run afterwards and saved as replays with their true times under labels that start with `past-` (`past-2026-12-12` to `past-2026-12-17`). One more past set, `past-2026-12-18`, holds a single hour: at 05:00 Paris time on 18 December the live job got no machine, so that hour was missed live and run afterwards the same way. The development week shows every other replay set. Weeks on the same database share one pool. However many weeks it reads, one copy of the server holds at most 4 connections (`MAX_CONNECTIONS` in `databases.py`).

Every response carries the usual security headers (`SECURITY_HEADERS` in `main.py`) and `X-Robots-Tag: noindex`, and the page has a robots meta tag: search engines don't list it. `/api/health` answers without touching the database.

The settings can also go in `.env`.

## Read-only, always

Every connection opens with `default_transaction_read_only=on` and a 10-second `statement_timeout`, so the page can't write and can't run a long query, whatever role it connects as. Use a read-only role anyway. A database the page can't reach, or one with no agent tables yet, shows as a plain message, not an error page.

## Links

The address bar holds the view, so any view can be shared:
`?source=development&label=dev-job-check&hour=2026-12-04T08:00:00Z&run=<agent_run_id>&step=answer&cite=q3`.
The live week is one set: the live hours and the past sets' hours in clock order, a live hour winning a clock run both ways, unless the live job only marked that hour as missed. Each hour, and each hour in the overview, still says how it truly ran (`run_kind`, and its `label` for a past hour). The development week shows the other replay sets, one set for each day. A `label` opens that one set alone. `page=scores` opens the Evaluation scores tab and `page=about` opens the Design tab; `page=design` opens it too. `hour` is the job's clock in UTC (the end of the last whole hour); the page shows it in Paris time. `cite` opens one cited tool call under the final answer.

The left and right arrow keys step one hour. In the trace, the up and down arrow keys (or `j` and `k`) move between steps, left and right go to the station's previous and next run, and Escape closes it.

## Run settings

Each run saves its own settings in `agent_runs.settings`: model, reasoning effort, turn limit, prompt version and tools. Runs saved before that column existed have none. For those, the trace shows the reasoning effort the code uses today, with a hover note saying so.

## API

Every route is a GET under `/api`. `NAME` is `development` or `live`. The live week takes no `label`; the development week needs one, and never a `past-` one. On the live week, a day with a past set takes its riders saved (the day's total and each hour's running total) from that set alone: every score write of a past set joins in the day's live hours (`velib.evals.saving.score_writer`). The forecast accuracy leaves out a past set's row on the days the live row already covers.

| Route | What it gives |
|---|---|
| `/health` | The server is up. It doesn't touch the database. |
| `/sources` | The weeks offered, and whether each can be read now. |
| `/sources/NAME/overview` | The ten stations, and each run set with its hours. |
| `/sources/NAME/hours/CLOCK?label=L` | One hour of one run set. `CLOCK` is a whole hour with its time zone. |
| `/sources/NAME/scores?label=A&label=B` | The week's scores, over all the run sets named (at most 31). The development week names one set for each day. |
| `/sources/NAME/day-saves?label=A&label=B` | The riders saved on each scored day, for the running total above the map. The same `label` rule. |
| `/sources/NAME/runs/RUN_ID` | One run's whole trace. |

## Tests

- API: `uv run pytest tests/web`, against a throwaway Postgres.
- Browser: start the server with the development week set up, then `uv run --project e2e_tests pytest e2e_tests --base-url http://127.0.0.1:8000`. They read the replay `dev-job-check` (4 Dec 2026).

## Map

`frontend/src/hour/map/paris.json` is drawn from two Paris open datasets, [arrondissements](https://opendata.paris.fr/explore/dataset/arrondissements/) and [voies d'eau](https://opendata.paris.fr/explore/dataset/plan-de-voirie-voies-deau/), credited "Ville de Paris, ODbL". No map service or account is needed.

## In the cloud

`infra/web.tf` runs the page on Cloud Run in Paris: one service, 1 to 2 copies, private until `web_public` is set. Its image is `docker/web.Dockerfile`; Google's Auth Proxy runs beside it, because the database takes no other connections. Both weeks read the live database as the `web` login, whose role `web_ro` reads the eight tables the page shows and nothing else. Nothing in it expires: it stays until someone removes it.

Set it up in this order.

1. **The role.** Release the collector with `scripts/release/deploy.sh`, which applies migration `affb63bd59f5` (role `web_ro`).
2. **The image.** `scripts/release/web_image.sh` builds it in Cloud Build and writes its digest to `infra/web_image.auto.tfvars` (Git ignores it).
3. **The service, private.** `terraform -chdir=infra plan -out=web.tfplan`, read it, then `terraform -chdir=infra apply web.tfplan`. This adds the `web` login and its password, the page's service account, the `velib-web` subnet, the Cloud Run API and the service.
4. **The connection cap.** Rerun `scripts/logins/limit_login_connections.py` as its docstring says, so `web` may hold at most 8 connections.
5. **Check it,** still private, before anything else:
   - The proxy started and reached Google's API: the `cloud-sql-proxy` container's logs say it is ready for connections, with no errors.
   - The proxy reached the database, and both weeks load: run `gcloud run services proxy velib-web --region europe-west9 --port 8081`, open <http://127.0.0.1:8081>, and switch between the two weeks.
   - `curl -sI http://127.0.0.1:8081/api/health` shows `200` with `x-robots-tag: noindex, nofollow`.
6. **Public:** set `web_public = true` in `infra/terraform.tfvars`, plan and apply as in step 3. `terraform -chdir=infra output -raw web_url` is the address to share.

To undo:

- **Private again:** set `web_public = false` (or remove the line), plan and apply.
- **A bad image:** run step 2 from a good commit, then step 3. Cloud Run keeps the old revision serving until the new one passes its health check.
- **Remove the page:** delete `infra/web_image.auto.tfvars`, plan and apply: the service goes. The subnet can be removed 1 to 2 hours later, once Cloud Run has let go of its addresses. Removing the login and its role takes `web` out of `logins.tf`, then a migration downgrade below `affb63bd59f5`.

