# Running this

**You don't need to run anything to see it work.** It runs by itself on Google Cloud: every hour
it collects the data, makes the forecasts and runs the agent. The
[dashboard](https://velib-web-3vxhhpqfba-od.a.run.app) shows each run and its scores.

These steps are for running the code yourself. You need [uv](https://docs.astral.sh/uv/), Docker
and, for the page, Node 24 or later.

## The tests

They start their own database, use no API key and cost nothing.

```bash
uv sync
uv run pytest
```

## One hour of the agent, on your machine

This loads two weeks of past data, forecasts 7 December and runs the agent for 18:00 in Paris
that day. It takes about 30 minutes, nearly all of it loading, and costs under $0.50.

1. Copy `.env.example` to `.env` and fill in `MISTRAL_API_KEY` and `EXA_API_KEY`.

2. Start a database, and make its tables and the agent's read-only login:

   ```bash
   docker run -d --name velib -e POSTGRES_PASSWORD=velib -e POSTGRES_DB=velib -p 127.0.0.1:5440:5432 postgres:17
   export DATABASE_URL=postgresql+psycopg://postgres:velib@127.0.0.1:5440/velib
   export LLM_DATABASE_URL=postgresql+psycopg://llm_station:velib@127.0.0.1:5440/velib
   uv run alembic upgrade head
   docker exec velib psql -U postgres velib -c "CREATE ROLE llm_station LOGIN PASSWORD 'velib' IN ROLE llm_asof_station_ro"
   ```

3. Load the station list and the past data, which are in `data/`, and build the hourly tables
   from them:

   ```bash
   docker exec velib psql -U postgres velib -c "CREATE TABLE list (id bigint, code text, name text, lat float, lon float, house text, street text, postcode text, city text, docks int, seen float, gap float, day text)"
   docker exec -i velib psql -U postgres velib -c "\copy list FROM STDIN CSV HEADER" < data/archives/hf_angelosaadeh_velib/stations.csv
   docker exec velib psql -U postgres velib -c "INSERT INTO stations SELECT id, code, name, lat, lon, docks, '2026-10-29' FROM list" -c "DROP TABLE list"
   load="uv run python -m velib.backfill"
   $load stations --archives data/archives --first 2026-11-23 --last 2026-12-07 --before 2026-12-08T00:00Z --pause-seconds 0
   $load flows --archives data/archives --first 2026-11-23 --last 2026-12-07 --before 2026-12-08T00:00Z
   $load reference-load --folder data/backfill/reference --first 2026-11-01 --last 2026-12-31
   $load weather-load --folder data/backfill/weather/single_runs --first-run 2026-11-22T00:00Z --last-run 2026-12-07T21:00Z --before 2026-12-08T00:00Z
   $load actuals --folder data/backfill/weather --first 2026-11-16 --last 2026-12-09
   uv run python - <<'PY'
   import asyncio, datetime
   from velib.collector.tables import hourly
   from velib.shared import config, database
   engine = database.make_engine(config.DatabaseSettings().database_url)
   sessions = database.make_session_factory(engine)
   asyncio.run(hourly.keep_up(datetime.datetime.now(datetime.UTC), session_factory=sessions))
   PY
   ```

4. Forecast, then run the agent. The unusual-trips check compares the last 3 hours with an older
   forecast, so it needs the hours before too:

   ```bash
   uv run python -m velib.forecast.jobs.hourly --commit local --replay trial --clock 2026-12-07T13:00Z --last-clock 2026-12-07T17:00Z
   uv run python -m velib.agent.job --replay trial --clock 2026-12-07T17:00Z
   ```

5. See it on the page, at <http://127.0.0.1:8000/?source=development&label=trial&hour=2026-12-07T17:00:00Z>:

   ```bash
   npm --prefix frontend ci && npm --prefix frontend run build
   export WEB_SOURCES='["development"]' WEB_DEVELOPMENT_DATABASE_URL=$DATABASE_URL
   uv run fastapi run
   ```

`docker rm -f velib` removes the database.

## The whole system, in your own Google Cloud project

Each script says at its top what it needs, and shows what it would change before it changes it.

1. **The cloud setup.** Make a private bucket for Terraform's state. Copy
   `infra/backend.hcl.example` to `infra/backend.hcl` and `infra/terraform.tfvars.example` to
   `infra/terraform.tfvars`, and fill them in. A new project takes two applies, because a login
   needs its database role first. This is the first one: everything except `infra/logins.tf` and
   `infra/web.tf`.

   ```bash
   gcloud storage buckets create gs://YOUR-PROJECT-ID-tfstate --location=europe-west9 --uniform-bucket-level-access
   gcloud storage buckets update gs://YOUR-PROJECT-ID-tfstate --versioning
   terraform -chdir=infra init -backend-config=backend.hcl
   ls infra/*.tf | grep -v -e logins.tf -e web.tf | xargs grep -h '^resource' |
     awk -F'"' '{print "-target=" $2 "." $4}' |
     xargs terraform -chdir=infra plan -input=false -out=setup.tfplan
   terraform -chdir=infra apply setup.tfplan
   ```

2. **The collector,** which also makes the database's tables and roles: `scripts/release/deploy.sh`.
   Then the second apply, for the logins:

   ```bash
   terraform -chdir=infra plan -out=logins.tfplan
   terraform -chdir=infra apply logins.tfplan
   ```

3. **The hourly forecast:** `scripts/release/forecast_hourly.sh`
4. **The hourly agent:** `scripts/logins/agent_job_secrets.sh PROJECT KUBE_CONTEXT .env`, then
   `scripts/release/deploy.sh --skip-collector` and `scripts/release/agent_job.sh`. It starts
   paused, and the last script prints the command that starts it.
5. **The dashboard:** [its README](src/velib/web/README.md#in-the-cloud) has the steps.

The two hourly jobs are set for 12 to 18 December: change `schedule` in
`deploy/forecast-hourly/cronjob.yaml` and `deploy/agent-job/cronjob.yaml` for other days.
