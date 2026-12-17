# Vélib' station agent

Every hour, this agent tells the operator of Vélib' Métropole, Paris's bike-share, which
stations need a **bike move** in the next 3 hours. A bike move is bikes added to a station or taken
away from it: how many, by when, and why. For example: _add 2 bikes by 11:00, because a
concert ends nearby_.

It also flags anything abnormal the operator should act on, such as a broken station.

This tab explains the design, with the tests behind its main choices. The other tabs show
it working:

- [_Agent runs_](?page=hours): each hour's moves on a map, with the agent's full trace behind
  every card.
- [_Evaluation scores_](?page=scores): how good the forecasts and decisions are.

## The problem

When a station is empty or full, riders are turned away, and that costs Vélib' twice. Riders
leave: yearly subscribers fell from 530,000 to 391,000 in a year
([press, July 2026](https://lebonbon.fr/paris/news/trouver-velib-marche-reve-bientot-realite/)).
And the operator pays fines: under
[its contract](https://agemob.fr/wp-content/uploads/2023/02/Marche-public-Velib-2026.zip),
it is fined every week for stations that are often empty or often full, and the rule gets
stricter on 1 January 2027. Fines came to €685,000 in 2025
([Agemob, April 2026](https://agemob.fr/wp-content/uploads/2026/05/16-04-2026-Comites-des-usagers.zip)).

> So this agent is scored on what matters most to the business: **riders saved**. A rider
> is saved when a move gives them a bike or a free dock that they would not have found
> otherwise.

## Focusing on 10 of Vélib's 1,525 stations

The agent covers 10 stations, to keep it affordable for this take-home. I
picked the stations where a move can help most. The history comes from a public archive of
Vélib's live feed on
[Hugging Face](https://huggingface.co/datasets/angelosaadeh/velib), which starts on 27
October 2026, and from my own collector after that.

From this history, I counted how many times a day each station ran out: it went from having
bikes to being empty, or from having free docks to being full. Then I kept the 5 that filled most often and the 5 that emptied most often. The list is in
`src/velib/agent/job/setup/day_stations.toml`.

## How it works

**Timestral**, Mistral's time-series model, forecasts three things at each station for the
next 3 hours: its bikes, pick-ups and returns. From that forecast, **code** picks the stations
where riders would be turned away in that time if no bikes moved, and any whose trips look
abnormal.

For each station that code picks, an **agent** on Mistral Large 4 combines Timestral's
forecast with live data, because the forecast knows a usual day and live data knows today.
Then it decides: add bikes, take some away, or leave the station alone, and by when.

The forecast tells the agent, hour by hour, how likely the station is to run out, how many
riders are coming, and how sure Timestral is. It can't know what's different about today: a concert ending nearby tonight, or a metro line
that closed an hour ago. Live data fills that gap. It comes from two places: the web, and a
curated bike-share database updated every hour.

Every fact the agent states cites the look-up it came from.

| The live data the agent checks                    |                                                                                     |
| ------------------------------------------------- | ----------------------------------------------------------------------------------- |
| The web                                           | Concerts and matches, strikes and marches, metro closures, closed streets           |
| A curated bike-share database, updated every hour | Bikes and free docks, recent trips, truck moves, nearby stations, weather, holidays |

![Data flows from the Vélib' and weather feeds through the collector into the database. Each hour Timestral forecasts, code lists the stations where riders would be turned away if no bikes moved, or whose trips look abnormal, the agent decides a move for each one, and the decisions are scored and shown on the activity dashboard.](how-it-works.svg)

1. **The collector** runs all the time. Every minute it reads Vélib's open data feed (bikes
   and free docks at each station) and the weather from Open-Meteo. It keeps every raw
   file, and builds 15-minute and hourly tables in Postgres. `src/velib/collector/`. The
   history from before the collector started, back to 27 October 2026, was loaded once from a
   public archive of the same feed on Hugging Face, by `src/velib/backfill/`.
2. **The forecast** starts at 8 past every hour. Timestral forecasts the 10 stations' bikes,
   pick-ups and returns for the next 3 hours, as a range. `src/velib/forecast/`.
3. **Code** turns the forecast into two lists, with no LLM. One holds every station where
   riders would be turned away in the next 3 hours if no bikes moved. The other holds every station whose trips look
   abnormal. `src/velib/agent/job/choosing/`.
4. **The agent** runs once for each station on either list, all at the same time, and
   decides its move. `src/velib/agent/review/`.
5. **The scores** are written once the hour is done. `src/velib/evals/`.
6. **The activity dashboard**, which you're reading, shows all of it, read-only. `src/velib/web/` and `frontend/`.

[`src/velib/README.md`](src/velib/README.md) maps every folder.

|              | Timestral                                                                                   | Code                                                                                                                         | Mistral Large 4                                                                                         |
| ------------ | ------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| Its job      | Forecasts bikes, pick-ups and returns, each as a range                                      | Picks the stations where riders would be turned away, or with abnormal trips, busiest first                                  | Decides each move, and reports anything the operator should act on, with its sources                    |
| Why this one | It's built for forecasting, and gives 21 levels for each hour, so it's clear how sure it is | Reading a forecast's range against a station's docks is arithmetic, so it needs no LLM, and gives the same answer every time | It can read the news and query the data, to find what the forecast can't know, and explain its decision |

The rest of this tab follows one hour through those steps.

## The forecast: three series for each station

Timestral forecasts three things for each station, for each of the next 3 hours:

- **Bikes:** how many bikes are docked at the end of the hour.
- **Pick-ups:** how many bikes riders take in the hour.
- **Returns:** how many bikes riders bring back in the hour.

**Where pick-ups and returns come from.** Vélib' publishes no trips. Its feed only says
how many bikes are at each station, about once a minute. So trips are worked out from how that
count changes, reading by reading. A fall of 2 is 2 pick-ups, and a rise of 2 is 2 returns.
A change of 10 or more within 5 minutes is a truck, so it's left out.

An empty station shows 0 pick-ups, but that doesn't mean nobody wanted a bike. If Timestral
saw that 0, it would learn that the hour is quiet, when it may be the busiest of the day. So
an hour where the station was empty for a short while has its pick-ups scaled up to a full
hour. An hour where it was empty for more than 15 minutes has them marked unknown, never 0,
and Timestral forecasts around the gap. Returns work the same way, with a full station. At
the 10 stations, about 13% of hours have their pick-ups or returns unknown.

**Why forecast trips, and not just bikes.** The bike count says which way a station is
heading and when it gets there. But it can't size a move. The count stops at 0 and at the
number of docks, so an empty station looks the same whether 2 riders or 20 wanted a bike.
Pick-ups and returns say how many riders are coming, which the agent needs to size a move. They also spot
a station that has gone wrong, as the anomaly list below shows. Compared with the
station's usual pattern, Timestral's trip forecasts miss by 11 to 12% less.

**What Timestral gives back.** Each series for each of the next 3 hours, at 21 levels from
1% to 99%. The value at 90% means "a 90% chance the real number is at or below this". So the
forecast is a range, not one number, and code can work out how many riders a station
would turn away. Timestral is called twice. Pick-ups and returns go in one call, as two parts
of one series, so the model sees them move together. Bikes go in the other.

### The covariates

These are the other series Timestral reads beside each station's own.
A _known_ covariate has values for the hours being forecast too. A _past_ one stops at the
present.

| Covariate                                  | Kind  | What it is                                                                                                                           | Why it's there                                                                                                                                                                               |
| ------------------------------------------ | ----- | ------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Weekend, public holiday, school holiday    | Known | Three 0-or-1 flags for each hour                                                                                                     | Riders ride differently on these days. Timestral reads every covariate as an amount, so a day type goes in as yes-or-no flags, not as one code where Sunday would count as six times Monday. |
| Rain, temperature, wind                    | Known | The weather forecast for the station's spot, as it was issued before each hour                                                       | Fewer people ride in the rain. Past hours hold the forecast too, never the weather measured afterwards, so the series means the same thing on both sides of the present.                     |
| Station shut, nearby stations shut         | Known | Whether this station was out of service, and how many stations within 300 m were. The last hour's value is kept for the hours ahead. | A shut station has no trips, and its riders go to the stations around it.                                                                                                                    |
| Pick-ups across the whole network          | Past  | All riders' pick-ups in Paris that hour                                                                                              | How busy the city is right now.                                                                                                                                                              |
| Minutes nearby stations were empty or full | Past  | Added up over the stations within 300 m                                                                                              | When the neighbours are empty, their riders come here.                                                                                                                                       |
| Bikes now                                  | Past  | The bike count, given to the pick-ups and returns call                                                                               | Where the day starts. A station with few bikes can't have many pick-ups.                                                                                                                     |

**What the covariates add.** I made the same forecasts again with no covariates at all,
for 525 past hours (20 November to 11 December), at all 10 stations, 1 to 3 hours ahead:
15,675 forecasts for each series. The covariates make pick-ups and returns more accurate,
and add nothing clear to the bike count.

[[test:covariates]]

The code is in `src/velib/forecast/model/`: `inputs.py` builds what Timestral reads, and
`forecaster.py` calls it.

## Which stations the agent looks at

The agent runs where the forecast expects to turn someone away. An LLM run costs money and
time, so it goes where riders are really at risk. Code, with no LLM, makes the list each
hour. `src/velib/agent/job/choosing/`.

**Stations where riders would be turned away.** For each of the ten stations, code takes
the bikes there now and plays the next 3 hours forward with no bikes moved, using
Timestral's average pick-ups and returns for each hour. A rider who would find no bike, or
no free dock, counts as turned away. A station gets a run when that adds up to at least 1
rider. The list puts the most riders first, and has no fixed length: a quiet hour can have
no runs, and a busy one can have more than five.

To pick that threshold, a fixed calculation's moves stood in for the agent's on 5 to 11
December, at the ten stations:

| Which stations get a run                            | Runs in the week | Riders saved |
| --------------------------------------------------- | ---------------- | ------------ |
| Any station with a 1% chance of filling or emptying | 1,431            | 368          |
| At least 1 rider turned away (the rule used)        | 236              | 344          |
| At least 2 riders turned away                       | 141              | 277          |

So the rule keeps 93% of the riders saved with about a sixth of the runs. In 67 of the
week's 168 hours, no station reached 1 rider. These riders saved come from the
calculation's moves, not the agent's. And the rule was chosen on the same days, so this
isn't a test of it. The setting is `min_turned_away` in
`src/velib/agent/job/setup/day_settings.toml`.

**Stations with abnormal trips.** These are stations whose trips have just done something
Timestral didn't expect. Code takes the forecast made 3 hours ago, and compares its range
for those 3 hours with the real trips:

- **Gone quiet:** real pick-ups and returns are at or below the 5% level. A station that
  should be busy has almost nobody using it.
- **Surge:** real pick-ups are above the 95% level. Many more riders than usual took bikes.

Why trips, and not the bike count? If a station breaks, its count just stands still, at say
8 bikes. That looks normal, because 8 is still inside the forecast's range. But its trips
drop to zero, which is below the range. On six stations known to have gone wrong, the bike
count's range caught none, and the trips' range caught all six. The levels were chosen to
fire about once a day across the ten stations: 26 first firings in 22 development days.

## Why the agent chooses the move itself

My first design had a calculation propose each move, and the agent keep or change it. I
tested that against an agent that chooses the move itself, from the forecast,
the database and the web.

To score a move, I replay the real day and count the riders who would have found a bike
or a free dock because of it. One part of that is an estimate: nobody records a rider who
came to an empty station and found no bike, or to a full one and found no dock. So for the
minutes a station was empty or full, I assume riders came at the station's usual rate.

On 8 and 10 December, at the ten stations, each agent ran once on Mistral Large 4. With no
moves at all, an estimated 289 riders would have been turned away.

[[test:proposal]]

The agent given a proposal kept it every time, so the proposal didn't add a second
opinion: the agent just followed it.

This is a small test: two development days, and one run of each agent. If hidden riders are half
the estimate, the proposed move does slightly better: 73 riders saved, against 66
choosing alone. It doesn't show that the agent beats a simple rule. The test is in
`src/velib/evals/experiments/proposal/`.

## The agent

`<to come once the new agent is merged: what it decides (the move, and reports to the
operator), its structured answer, its two tools, how it cites its sources, the checks on
its answer, the note it leaves for its next run, and what happens when a run fails>`

## How it's checked

Each question has its own section on the [_Evaluation scores_](?page=scores) tab, with the numbers
for every day the agent has run. Before the take-home week, the agent was run on
development days, 5 to 11 December 2026. Every setting and instruction was worked out on
days that include them, so they are not a test set.

**Is the forecast accurate?** Timestral is compared with the station's usual pattern: the
average for that hour on the same kind of day. On the 22 development days (20 November to
11 December), it misses by 5 to 9% less on bikes, and 11 to 12% less on pick-ups and
returns, 1 to 3 hours ahead. Its range is honest: the real number falls inside the 90% range
89 to 90% of the time.

**Do the moves save riders?** Each move is replayed against the real day, and compared
with no move at all. Part of the count is an estimate, as
[Why the agent chooses the move itself](#why-the-agent-chooses-the-move-itself) explains.
`<riders saved on the development days: to come>`

**Is the agent's reasoning sound?** Two judges on Claude, a different model family from the
agent, read every run. _Groundedness_ checks each claim against the source it cites.
_Agent judgement_ reads the whole trace, and asks whether each decision follows from what
the agent found. `<results: to come>`

**Did each design choice earn its place?** Each test sits beside the choice it settled.

| Choice                                                  | Test                                       | Result                                                                            |
| ------------------------------------------------------- | ------------------------------------------ | --------------------------------------------------------------------------------- |
| Covariates in the forecast                              | With and without, 525 past hours           | Pick-ups and returns about 2% more accurate; no gain on bikes                     |
| The agent chooses the move, with no calculated proposal | Both ways, 8 and 10 December, one run each | 161 riders saved against 95; 66 against 73 if hidden riders are half the estimate |
| `<more to come>`                                        |                                            |                                                                                   |

## System design

Everything runs on Google Cloud in Paris (`europe-west9`). Terraform in `infra/` sets up
the network, the cluster, the database, the dashboard, the logins and the alerts. Each program
on the cluster has its folder in `deploy/`, and its image in `docker/`.

![The cloud setup. Inside a private network: a GKE Autopilot cluster runs the collector, the hourly forecast and the hourly agent; a Cloud SQL Postgres database has only a private address. Outside: the activity dashboard on Cloud Run, which reaches the database through the private network; and the outside services the cluster calls through Cloud NAT: the Vélib' and weather feeds, Mistral, Exa and Claude.](cloud.svg)

### What runs where

| Program                | Runs as                                    | When              | Machine                                                                                                                     | Its files                 |
| ---------------------- | ------------------------------------------ | ----------------- | --------------------------------------------------------------------------------------------------------------------------- | ------------------------- |
| Collector              | Kubernetes Deployment, 2 copies in 2 zones | All the time      | Autopilot's default nodes, 0.25 CPU each                                                                                    | `deploy/base/`            |
| Forecast               | Kubernetes CronJob                         | 8 past every hour | Its own e2-standard-4 node, 3 CPUs and 8 GiB for the pod. Timestral's weights are in the image, so it never downloads them. | `deploy/forecast-hourly/` |
| Agent, then its scores | Kubernetes CronJob                         | 8 past every hour | The forecast's node, 0.15 CPU. Up to 10 agent runs at once, as async tasks in one container.                                | `deploy/agent-job/`       |
| Activity dashboard     | Cloud Run, 1 to 2 copies                   | All the time      | 1 CPU                                                                                                                       | `infra/web.tf`            |
| Database               | Cloud SQL, Postgres 17                     | All the time      | 1 CPU, 3.75 GB, a standby in a second zone                                                                                  | `infra/database.tf`       |

The forecast and the agent are two jobs, not one, because they need different machines:
Timestral needs a 1.2 GB image and several CPUs, and the agent needs little. Neither calls
the other. Each takes the hour as its only input and waits in the database for what it
needs. The schedules cover the take-home week, 12 to 18 December 2026, Paris time. Two
one-off jobs end it: one stops the collectors at 01:15 on 19 December, and one writes the
last scores at 01:25.

### One hour, minute by minute

![One hour on a timeline. At 7.5 minutes past, the collector finishes the hour's rows. At 8 past, the forecast and agent jobs start. The forecast waits for the rows until 20 past, and stops itself at 35 past. The agent waits for the forecast until 25 past; its runs are stopped at 35 past, and the job is stopped at 40 past.](one-hour.svg)

1. **7.5 past.** The collector finishes the rows of the hour that has just ended.
2. **8 past.** Both jobs start. The forecast checks every 15 seconds for the hour's rows,
   then forecasts and saves in one transaction, so nobody ever reads half an hour.
3. **Soon after.** The agent job sees the forecast, works out the two lists, runs the agent
   for each listed station, and saves every answer. Then it writes the hour's scores and
   runs the judges, with 3 minutes for that step.
4. **35 past.** Any agent run still going is stopped. Its station gets no move, and the
   dashboard shows the run failed.

### When something goes wrong

| What happens                                                    | What the system does                                                                                                                          |
| --------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| A container crashes, or its machine dies                        | Kubernetes starts a new pod that redoes the hour from the start, up to 2 more times. A pod moved off its machine by GKE doesn't use up a try. |
| A retry finds the hour already done                             | The forecast does nothing. The agent replaces that hour's answers. So an hour never has two sets of answers.                                  |
| The hour's rows aren't in by 20 past                            | The forecast is saved as missed. If only some stations are late, it forecasts the rest.                                                       |
| The forecast isn't in by 25 past                                | The agent's hour is saved as missed.                                                                                                          |
| One agent run fails or hits its limit                           | The other runs carry on. If it still fails after its retries, that station gets no move, and the dashboard shows the run failed.              |
| Anything still running at 36 past (forecast) or 40 past (agent) | Kubernetes stops it.                                                                                                                          |
| A missed hour                                                   | It stays missed, and is never filled in later. The dashboard shows it.                                                                        |

Seven alerts send an email. Five watch the collector: no station feed for about 10 minutes,
and no new 15-minute, trip, hourly or weather rows for longer than they take to come. Two
watch the forecast: a missed hour, and a failed Job. `infra/alerts.tf` and
`infra/forecast_alerts.tf`.

### Who can read what

Each program logs in to the database as its own login, and each login can do only what its
program needs.

| Login                           | Used by                                | Can read                                    | Can write                                                                         |
| ------------------------------- | -------------------------------------- | ------------------------------------------- | --------------------------------------------------------------------------------- |
| The collector's Google identity | Collector, and the database migrations | Everything                                  | Everything. It needs this to grant table rights without a password-holding admin. |
| `agent`                         | Forecast and agent jobs                | Every table                                 | Only the `agent` schema                                                           |
| `llm_station`                   | The agent's own SQL queries            | 9 views, each cut at the hour being decided | Nothing                                                                           |
| `web`                           | The activity dashboard                 | The 8 tables the dashboard shows            | Nothing. Every connection is read-only, with a 10-second limit per query.         |

The agent writes its own SQL, so its access is locked down three ways:

- **The login.** `llm_station` can read 9 views and nothing else. Each view shows only rows
  from before the hour being decided, so the agent can't see the future, even on a past day.
- **A check at start.** The job checks that the login can read exactly those 9 views, and
  runs no agent if it can read anything more or anything less
  (`src/velib/agent/job/setup/login.py`).
- **A gate on each query.** Before a query runs, code refuses any table outside those views,
  the database's own catalog, and functions that could reveal settings or run text as SQL.
  The gate is a backstop. The login and the views are what keep the data safe.

Other safeguards:

- **Passwords.** Terraform makes the database passwords and keeps them in Secret Manager,
  never in its own state. Scripts copy them into Kubernetes without printing them. The
  Mistral, Exa and Claude keys sit in a Kubernetes Secret. No service account has a key
  file.
- **The network.** The database has no public address. The cluster's nodes have none
  either, and reach the internet only through Cloud NAT. The cluster's control plane is
  reached only through its DNS endpoint, with an IAM check.
- **The dashboard.** It is private until a setting, `web_public`, is turned on. Search engines
  are told not to index it.

### How a release happens

Images are built in Cloud Build and deployed by their digest, so the cluster runs exactly
the image that was built. GitHub Actions runs the commit checks, a dependency audit, and
every migration on an empty Postgres. It deploys nothing: each release is a script run by
hand, and each one refuses a Git tree with uncommitted changes.

A fresh setup goes in this order:

1. **Cloud setup:** `terraform -chdir=infra apply`, after creating the state bucket (see
   "Run it yourself" below). The database logins wait for step 2.
2. **Collector and migrations:** `scripts/release/deploy.sh` builds the image, runs every
   database migration as a Job, then starts the collectors.
3. **Logins:** a second Terraform apply makes the `agent`, `llm_station` and `web` logins.
   `scripts/logins/check_logins.sh` then checks what each can and can't do.
4. **Forecast:** `scripts/release/forecast_hourly.sh`.
5. **Agent:** `scripts/logins/agent_job_secrets.sh` makes its keys. There's no release
   script for the agent's CronJob yet: it's applied with `kubectl apply -k`, in the order
   [`deploy/agent-job/cronjob.yaml`](deploy/agent-job/cronjob.yaml) gives.
6. **Dashboard:** `scripts/release/web_image.sh`, then a Terraform apply.

The step-by-step guides are in [`deploy/forecast-hourly/README.md`](deploy/forecast-hourly/README.md),
[`deploy/forecast-backfill/README.md`](deploy/forecast-backfill/README.md) and
[`src/velib/web/README.md`](src/velib/web/README.md).

## Run it yourself

You need [uv](https://docs.astral.sh/uv/), Node, and Docker (the tests start a throwaway
Postgres in a container).

```bash
uv sync                                        # Python 3.14 and every dependency
npm --prefix frontend ci                       # the dashboard's dependencies
uv run pytest                                  # every test, on a fresh database
uvx pre-commit run --all-files                 # the commit checks: lint, types, tests, infra
```

To run the dashboard on your own machine, see [`src/velib/web/README.md`](src/velib/web/README.md).

To deploy to your own Google Cloud project, first create a bucket for Terraform's state,
then copy the two example files and fill them in:

```bash
gcloud storage buckets create gs://<project>-tfstate --location=europe-west9 \
  --uniform-bucket-level-access --public-access-prevention
cp infra/backend.hcl.example infra/backend.hcl
cp infra/terraform.tfvars.example infra/terraform.tfvars
terraform -chdir=infra init -backend-config=backend.hcl
```

Then follow the release order above.
