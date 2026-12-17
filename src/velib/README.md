# What is where

Data flows down this list: the collector saves it, Timestral forecasts from it, the agent decides, the evals score, the page shows.

| Folder | What it does | Its folders |
|---|---|---|
| `collector/` | Always on. Fetches the Vélib' and weather feeds and builds the tables. | `feeds/` fetches; `tables/` builds the 15-minute rows, rider flows and hourly rows |
| `backfill/` | Run once. Loads the past, from before the collector started. | `loading/` writes rows in bulk; `tables/` has one module for each kind of past row |
| `forecast/` | Timestral. Forecasts bikes, pick-ups and returns every hour. | `model/` is Timestral, its inputs and covariates; `jobs/` are the commands; `saving/` is the saved forecasts |
| `agent/` | The agent. Decides for each station that may fill or empty. | `job/` runs one hour; `review/` is the LLM's work on one station |
| `evals/` | Says how good the forecasts and decisions are. | See [its README](evals/README.md) |
| `web/` | The server behind the activity page. | `activity/` is the hour view; `judging/` is the judges' marks. See [its README](web/README.md) |
| `shared/` | What they all use: settings, the database, its tables, logs, file storage. | |

## Inside the agent

| Folder or file | What it holds |
|---|---|
| `agent/job/run.py` | One hour from start to finish |
| `agent/job/setup/` | The job's settings, its stations, its database login |
| `agent/job/gathering/` | Reads the hour's data and writes each station's context |
| `agent/job/choosing/` | Works out which stations need the agent, and the proposed move |
| `agent/review/station/` | The agent's instructions, its context, and the answer it must give |
| `agent/review/tools/` | Its two tools: SQL queries, and web search |
| `agent/review/` | The loop that runs the LLM, and the checks on its answer |
| `agent/tables.py` | The tables for the saved forecasts, and for the agent's runs and decisions |

## Outside this folder

- `frontend/src/`: the activity page. `hour/` is the map view, `trace/` the agent trace, `scores/` the Scores view, `design/` the tests behind the design, `common/` what they share, `lib/` the server calls, times and links, `styles/` the stylesheets.
- `tests/`: the same folders as here, plus `database/` (migrations and what each login may read), `release/` (scripts and cluster files) and `support/` (shared fakes).
- `scripts/`: `release/` puts programs on the cluster, `logins/` sets up and checks database logins, `runs/` starts a development day, `page/` draws the page's map. The three `check_*.py` files are the commit checks.
- `deploy/`: one folder for each program on the cluster. `docker/`: one image for each.
- `infra/`: the Google Cloud setup. `migrations/`: the database's changes, in order.
