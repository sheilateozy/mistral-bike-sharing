# What is where

Data flows down this list: the collector saves it, Timestral forecasts from it, the agent decides, the evals score, the page shows.

| Folder | What it does | Its folders |
|---|---|---|
| `collector/` | Always on. Fetches the Vélib' and weather feeds and builds the tables. | `feeds/` fetches; `tables/` builds the 15-minute rows, rider flows and hourly rows |
| `backfill/` | Run once. Loads the past, from before the collector started. | `loading/` writes rows in bulk; `tables/` has one module for each kind of past row |
| `forecast/` | Timestral. Forecasts bikes, pick-ups and returns every hour. | `model/` is Timestral, its inputs and covariates; `jobs/` are the commands; `saving/` is the saved forecasts |
| `agent/` | The agent. Each hour, it picks the stations where the forecast turns away at least 1 rider in the next 3 hours, or where trips look unusual. Then it chooses what to do at each one. | `job/` runs one hour; `station_agent/` is the agent's work on one station |
| `evals/` | Says how good the forecasts and decisions are. | See [its README](evals/README.md) |
| `web/` | The server behind the activity page. | `hour_view/` is the hour view and the judges' marks; `scores_view.py` is the Scores view. See [its README](web/README.md) |
| `shared/` | What they all use: settings, the database, its tables, logs, file storage. | |

## Inside the agent

| Folder or file | What it holds |
|---|---|
| `agent/job/run_hour.py` | One hour from start to finish |
| `agent/job/setup/` | The job's settings, its stations, its database login |
| `agent/job/gather_facts/` | Reads the hour's data and writes each station's context |
| `agent/job/choose_stations/` | Works out which stations need the agent, and in what order |
| `agent/station_agent/loop.py` | The loop that calls the model and its tools until the agent answers |
| `agent/station_agent/prompts/` | What the agent reads: the instructions, the context, and the SQL tool's description |
| `agent/station_agent/station_task.py` | Builds `submit_decision`, the structured answer, for one station and hour |
| `agent/station_agent/answer.py` and `answer_checks.py` | The fields of that answer, and the checks on it |
| `agent/station_agent/tools/` | Its two tools: SQL queries, and web search |
| `agent/tables.py` | The tables for the saved forecasts, and for the agent's runs and decisions |

## Outside this folder

- `frontend/src/`: the activity page. `hour/` is the Agent runs view and its map, `trace/` the agent trace, `scores/` the Evaluation scores view, `writeup/` the Design write-up, `design/` the test figures shown in it, `common/` what they share, `lib/` the server calls, times and links, `styles/` the stylesheets.
- `tests/`: the same folders as here, plus `database/` (migrations and what each login may read), `release/` (scripts and cluster files) and `support/` (shared fakes).
- `scripts/`: `release/` puts programs on the cluster, `logins/` sets up and checks database logins, `runs/` runs past development days by hand, one day or the whole week, `page/` draws the page's map. The three `check_*.py` files are the commit checks.
- `deploy/`: the cluster's files. `base/` is the collector and the migrations, `agent-job/` the hourly agent and its scores, `forecast-hourly/` and `forecast-backfill/` the forecasts, `overlays/example/` the values each project fills in.
- `docker/`: three images. `forecast` runs Timestral, `light` runs the collector, the migrations and the agent job, and `web` serves the page.
- `infra/`: the Google Cloud setup. `migrations/`: the database's changes, in order.
