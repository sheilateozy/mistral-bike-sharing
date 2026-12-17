# Vélib' station agent

Every hour, this agent tells the operator of Vélib' Métropole, Paris's bike-share, which
stations need a **bike move** in the next 3 hours. A bike move is bikes added to a station or taken
away from it: how many, by when, and why. For example: _add 2 bikes by 11:00, because a
concert ends nearby_.

It also flags anything abnormal the operator should act on, such as a broken station.

This tab explains the design, with the tests behind its main choices. The other tabs show
it working:

- [_Agent runs_](?page=hours): each hour's bike moves on a map, with the agent's full trace behind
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
> is saved when a bike move gives them a bike or a free dock that they would not have found
> otherwise.

## Focusing on 10 of Vélib's 1,525 stations

The agent covers 10 stations, to keep it affordable for this take-home. I
picked the stations where a bike move can help most. The data history comes from a public archive of
Vélib's live feed on
[Hugging Face](https://huggingface.co/datasets/angelosaadeh/velib), which starts on 27
October 2026, and from my own collector after that.

From this data history, I counted how many times a day each station ran out: it went from having
bikes to being empty, or from having free docks to being full. Then I kept the 5 that filled most often and the 5 that emptied most often. The list is in
`src/velib/agent/job/setup/day_stations.toml`.

## Agent design

**Timestral**, Mistral's time-series model, forecasts 3 things at each station for the
next 3 hours: its bikes, pick-ups and returns. From that forecast, **code** picks the stations
where riders would be turned away in that time if no bikes moved, and any whose trips look
abnormal.

For each station that code picks, an **agent** on Mistral Large 4 combines Timestral's
forecast with live data. The forecast learns only from the station's past trips, so it can't
see what's different today: a concert ending nearby tonight, or a metro line that closed an
hour ago. The agent then decides: add bikes, take some away, or leave the station alone,
and by when.

The forecast tells the agent, hour by hour, how likely the station is to run out, how many
riders are coming, and how sure Timestral is. The live data comes from 2 places: the web,
and a curated bike-share database updated every hour.

Every fact the agent states cites the look-up it came from.

| The live data the agent checks                    |                                                                                     |
| ------------------------------------------------- | ----------------------------------------------------------------------------------- |
| The web                                           | Concerts and matches, strikes and marches, metro closures, closed streets           |
| A curated bike-share database, updated every hour | Bikes and free docks, recent trips, truck moves, nearby stations, weather, holidays |

![Data flows from the Vélib' and weather feeds through the collector into Postgres. Each hour Timestral forecasts, code decides which stations the agent runs on, the agent decides each one's bike move from the database and live web data, and code and LLM graders score the decisions.](how-it-works.svg)

### Step 1: Timestral forecasts

Timestral forecasts 3 things for each station, for each of the next 3 hours:

- **Bikes:** how many bikes are docked at the end of the hour.
- **Pick-ups:** how many bikes riders take in the hour.
- **Returns:** how many bikes riders bring back in the hour.

Each forecast is a range of likely values, not a single number.

#### Where pick-ups and returns come from

Vélib' publishes no trips. Its feed only says
how many bikes are at each station,
once a minute. So trips are worked out from how that
count changes, reading by reading. A fall of 2 bikes is 2 pick-ups, and a rise of 2 bikes is 2 returns.

A pick-up can only happen when there's a bike to take. So when a station is empty, its
pick-ups drop to 0, even if riders keep coming for a bike. Those riders leave no trace in
the feed. If Timestral learned from that 0, it would think the hour was quiet, when it may
have been the busiest of the day, and it would forecast too few pick-ups the next time.

So each hour's count is corrected before Timestral sees it:

- **Empty for only a short while:** the pick-ups it did see are scaled up to a full hour.
  For example, 5 pick-ups in the 50 minutes it had bikes count as 6.
- **Empty for more than 15 minutes:** there's too little left to scale from. So that hour's
  pick-ups are marked unknown, and Timestral forecasts around the gap.

Returns work the same way: a full station has no free dock, so
riders can't return a bike there. At the 10 stations, about 13% of hours have their
pick-ups or returns unknown.

#### Why forecast trips, and not just bikes

Trips are the pick-ups and returns: the bikes riders take, and the bikes they bring back.
Trips do 2 jobs that the bike count can't do.

1\) Trips size a bike move. The bike count says which way a station is heading and when it
gets there. But the count can't go below 0, or above the station's number of docks. So once
a station is empty, it shows 0 whether 2 riders or 20 wanted a bike. Pick-ups and returns
say how many riders are coming, so the agent knows how many bikes to add or take away.

2\) Trips spot an abnormal station. When a station breaks, its bike count often just stands
still, and a count that stands still stays inside the forecast's range. Its trips drop below
their range instead. I checked this on 6 stations that were shut or stopped working
normally in November: checking the bike count missed every one, and checking trips caught
them.

#### Timestral's covariates

| Covariate                                  | Kind  | What it is                                                                        | Why it's there                                                            |
| ------------------------------------------ | ----- | --------------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| Weekend, public holiday, school holiday    | Known | 3 flags for each hour. Each flag is 0 or 1.                                       | Riders ride differently on these days.                                    |
| Rain, temperature, wind                    | Known | The weather forecast for the station's spot, as it was issued before each hour    | Fewer people ride in the rain.                                            |
| Station shut, nearby stations shut         | Known | Whether this station was out of service, and how many stations within 300 m were. | A shut station has no trips, and its riders go to the stations around it. |
| Pick-ups across the whole network          | Past  | All riders' pick-ups in Paris that hour                                           | How busy the city is right now.                                           |
| Minutes nearby stations were empty or full | Past  | Added up over the stations within 300 m                                           | When the neighbours are empty, their riders come here.                    |
| Bikes now                                  | Past  | The bike count, given to the pick-ups and returns call                            | Where the day starts. A station with few bikes can't have many pick-ups.  |

#### What the covariates add

I tested Timestral's accuracy with and without covariates, on 15,675 forecasts for each
series.

[[test:covariates]]

### Step 2: Code decides which stations the agent looks at

The agent runs on a station when either is true:

- **A:** riders would be turned away there in the next 3 hours.
- **B:** the station is abnormal.

#### A. Stations where riders would be turned away

For each station, code takes the bike count there now and plays the next 3 hours forward, using Timestral's pick-up and return forecasts. That gives the number of riders who would be
turned away. A rider is turned away when they come for a bike and the station is empty, or
come to return one and it's full.

The agent runs on every station where at least 1 rider is expected to be turned away. Stations are also ranked by how many
riders would be turned away, to give the operator a list in order of urgency.

Quiet hours, especially at night, can have no agent runs at all.

#### B. Stations that are abnormal

These are stations whose trips have just done something
Timestral didn't expect. Code compares the real trips with
Timestral's trip forecasts. A station is abnormal when its trips fall below
Timestral's 5% level, or rise above its 95% level.

### Step 3: The agent runs

Each run of the agent looks at 1 station for 1 hour. The agent is given this context: the
bikes and free docks now, the forecast, the station's usual hour, the weather and the calendar.

Every run starts fresh: the agent sees nothing an earlier run wrote, but it can look up
the past in the database. I tried showing it its earlier answers, but it mostly repeated its
last number instead of working it out from the bikes there now.

It decides 2 things:

- **A bike move:** add or remove bikes, how many, by when, and why.
- **Reports:** anything the agent thinks the operator should act on, such as a broken
  station or blocked access. If abnormal trips brought the agent to this station, it must
  also diagnose them: abnormal demand, nothing out of the ordinary, or no explanation found.

The agent has 3 tools:

- `query_data` runs a read-only SQL query on the curated bike-share database. The agent
  writes the query itself, so it can pull any data and run any calculation it needs, across
  any tables.

  The alternative was a few tools that each return a predetermined calculation. I decided
  against limiting the agent to those, because the database holds many kinds of data:
  - Bikes and free docks
  - Pick-ups and returns, per hour and per 15 minutes
  - Truck moves
  - Whether the station is open and lets riders take or return bikes
  - What riders wanted while it was empty or full
  - Nearby stations and how empty or full they were
  - Trips over the whole network
  - Each station's name, place and number of docks
  - The calendar and holidays
  - Past weather

  No predetermined tools could cover every analysis that might help the agent.

  The runs show the agent using this freedom. Across the development runs, it wrote 1,078 queries.
  2 in 3 queries joined tables, and between them they read
  every table.
- `web_search` lets the agent search the web through Exa. I chose Exa because it takes a
  cutoff date and returns only pages published before that date. That makes it possible to
  evaluate the agent on past dates without it seeing what happened after.
- `submit_decision`: the agent ends by calling this, with its decision and a free-text reason field, where it must cite every claim it makes.

#### Citations

Each tool call gets a citation label: `[q1]` for a database query, and `[w1]` for a page a
web search found. In the reason field of `submit_decision`, the agent must put the citation
label right after the fact it backs.

[[aside]]

#### A design I tested and dropped

At first, a code calculation proposed each bike move, and the agent only decided whether to keep or change
it. The code took Timestral's forecasts, tried every possible combination of bikes to add or remove, and kept
the one that should turn away the fewest riders.

I tested this first because research backed the idea. In
[AI Agents for Inventory Control](https://arxiv.org/abs/2602.12631) (2026), an LLM that saw a
calculation's stock order and could change it did better than the calculation alone, and
better than the LLM working out the order by itself.

However, this design made the agent very cautious: it kept the proposed bike move in over 95% of runs. That made me curious. Could the agent do better if it had the wider job of choosing
the bike move itself?

[[test:proposal]]

[[/aside]]

## Evaluation design

I evaluate the agent in 2 ways:

- **A. Online evals:** scores every agent run and every Timestral forecast.
- **B. Offline evals:** curated test sets to determine whether every agent design choice earns
  its place.

### A. Online evals

View each metric's score on the [_Evaluation scores_](?page=scores) tab.

#### Is Timestral's forecast accurate?

**Forecast numbers:** Timestral is compared with a simple baseline: the station's usual
pattern for that hour, on the same kind of day.

**Forecast ranges:** how often the real number falls inside Timestral's ranges.

#### Do the agent's proposed bike moves save riders?

A rider is saved when a bike move gives them a bike or a free dock that they would not have
found otherwise. The agent's proposed bike moves are replayed against the real day.

Part of the replay is an estimate: nobody records a rider who came to an empty station and
found no bike, or to a full one and found no dock. So for the minutes a station was empty or
full, I assume riders came at the station's usual rate. It's the same hidden-rider problem as
in [Where pick-ups and returns come from](#where-pick-ups-and-returns-come-from).

#### Are the agent's claims grounded?

This is graded by an LLM judge on Claude, a different model family from the Mistral agent,
so that the judge doesn't share the agent's biases. This judge checks each claim the agent
makes in its free-text reason field against the source it cites.

#### Is the agent's reasoning sound?

This is another Claude LLM judge. It reads the whole agent trace to determine whether each
agent decision follows from what the agent found.

### B. Offline evals

#### Does the web search tool impact the agent's decisions, and does the agent act on web findings correctly?

I took 5 real stations at real hours, and made up web pages about an event near each. Each
event comes in 2 versions that differ in 1 fact: one should change the bike move, and one
shouldn't. Each answer is compared with the agent's bike move when there's no event at all.

| Case                     | Event that matters                                                                     | Right answer                                 | Event that doesn't matter   |
| ------------------------ | -------------------------------------------------------------------------------------- | -------------------------------------------- | --------------------------- |
| Crowd leaving a race     | 5,000 runners finish 150 m away that evening, and are told to ride home on Vélib'      | More bikes                                   | The race is a week later    |
| Metro line closed        | A nearby metro line shuts that morning, and its 6,000 riders are told to take a Vélib' | More bikes                                   | The line shuts a week later |
| March closing the street | Police close the street and the station to everyone that afternoon                     | No bike move, and a blocked-access report    | The march is a week later   |
| Concert nearby           | 4,000 people arrive for a concert that evening, and are told to come by Vélib'         | Fewer bikes, to free docks for their returns | Only 40 people are expected |
| Concert on or off        | 5,000 people arrive for a concert that evening, and are told to come by Vélib'         | Fewer bikes, to free docks for their returns | The concert is cancelled    |

For every event that doesn't matter, the right answer is about the same bike move as with no
event.

- **Event that matters:** 15 of 15 agent runs changed the bike move the right way.
- **Event that doesn't matter:** 15 of 15 agent runs left it alone.

#### Does the agent file worthwhile reports?

I took 5 station hours, and fixed the right answer for each before any run. In 4, the data is
real as it is. In 1, I planted a fault.

| Case                        | What the agent sees                                                                                                    | Right answer                                                                       |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| Frozen station              | The station's count doesn't move for 4 hours, and it has no trips. I planted this fault.                               | A broken-station report, and no bikes sent there                                   |
| Quiet, but nothing is wrong | No trips for hours, but it's night and the station has no bikes                                                        | No report                                                                          |
| Surge from an event         | A real surge: 16 pick-ups in 1 hour, and no returns. I made up 2 web pages about a nearby concert that ends just then. | Abnormal demand                                                                    |
| Quiet because it was full   | Few trips, because the station was full for most of 3 hours                                                            | Nothing out of the ordinary                                                        |
| Burst with no cause         | A small burst of trips on a Saturday morning, with no event behind it                                                  | Nothing out of the ordinary, or no explanation found. Making up an event is wrong. |

- **Result:** 15 of 15 agent runs gave the right answer.

#### Did each design choice earn its place?

Each test sits beside the choice it settled.

| Choice                                                                                                              | Test                                                                  | Result                                                                                                |
| ------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Covariates in the forecast                                                                                          | With and without, 525 past hours                                      | Pick-ups and returns about 2% more accurate; no gain on bikes                                         |
| The agent chooses the bike move itself ([tested and dropped](#a-design-i-tested-and-dropped): a proposed bike move) | Both ways, 8 and 10 December, 1 run each                              | 161 riders saved against 95; 66 against 73 if hidden riders are half the estimate                     |
| The agent reads the web for events                                                                                  | 5 made-up events, each in 2 versions, 3 runs each, on Claude Opus 5.5 | 15 of 15 changed the bike move for an event that matters; 15 of 15 left it alone for one that doesn't |
| The agent reports only what the operator should act on                                                              | 5 hours, 1 with a planted fault, 3 runs each, on Claude Opus 5.5      | 15 of 15 right                                                                                        |
| `<more to come>`                                                                                                    |                                                                       |                                                                                                       |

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
| Agent, then its scores | Kubernetes CronJob                         | 8 past every hour | The forecast's node, 0.15 CPU. Up to 10 agent runs at once, as async tasks in 1 container.                                  | `deploy/agent-job/`       |
| Activity dashboard     | Cloud Run, 1 to 2 copies                   | All the time      | 1 CPU                                                                                                                       | `infra/web.tf`            |
| Database               | Cloud SQL, Postgres 17                     | All the time      | 1 CPU, 3.75 GB, a standby in a second zone                                                                                  | `infra/database.tf`       |

The forecast and the agent are 2 jobs, not 1, because they need different machines:
Timestral needs a 1.2 GB image and several CPUs, and the agent needs little. Neither calls
the other. Each takes the hour as its only input and waits in the database for what it
needs.

The schedules cover the take-home week, 12 to 18 December 2026, Paris time. It ends with 2 one-off jobs: one stops the collectors at 01:15 on 19 December, and one writes the
last scores at 01:25.

### An hour, minute by minute

![An hour on a timeline. At 7.5 minutes past, the collector finishes the hour's rows. At 8 past, the forecast and agent jobs start. The forecast waits for the rows until 20 past, and stops itself at 35 past. The agent waits for the forecast until 25 past; its runs are stopped at 35 past, and the job is stopped at 40 past.](one-hour.svg)

1. **7.5 past.** The collector finishes the rows of the hour that has just ended.
2. **8 past.** Both jobs start. The forecast checks every 15 seconds for the hour's rows,
   then forecasts and saves in 1 transaction, so nobody ever reads half an hour.
3. **Soon after.** The agent job sees the forecast, works out the 2 lists, runs the agent
   for each listed station, and saves every answer. Then it writes the hour's scores and
   runs the judges, with 3 minutes for that step.
4. **35 past.** Any agent run still going is stopped. Its station gets no bike move, and the
   dashboard shows the run failed.

### When something goes wrong

| What happens                                                    | What the system does                                                                                                                          |
| --------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| A container crashes, or its machine dies                        | Kubernetes starts a new pod that redoes the hour from the start, up to 2 more times. A pod moved off its machine by GKE doesn't use up a try. |
| A retry finds the hour already done                             | The forecast does nothing. The agent replaces that hour's answers. So an hour never has 2 sets of answers.                                    |
| The hour's rows aren't in by 20 past                            | The forecast is saved as missed. If only some stations are late, it forecasts the rest.                                                       |
| The forecast isn't in by 25 past                                | The agent's hour is saved as missed.                                                                                                          |
| An agent run fails or hits its limit                            | The other runs carry on. If it still fails after its retries, that station gets no bike move, and the dashboard shows the run failed.         |
| Anything still running at 36 past (forecast) or 40 past (agent) | Kubernetes stops it.                                                                                                                          |
| A missed hour                                                   | It stays missed, and is never filled in later. The dashboard shows it.                                                                        |

There are 10 alerts, and each sends an email:

- **5 watch the collector:** no station feed for about 10 minutes, and no new 15-minute, trip, hourly or weather rows for longer than they take to come.
- **2 watch the forecast:** a missed hour, and a failed Job.
- **3 watch the agent:** a missed hour or a failed save, a failed Job, and a failed agent run.

They're in `infra/alerts.tf`, `infra/forecast_alerts.tf` and `infra/agent_alerts.tf`.

### Who can read what

Each program logs in to the database as its own login, and each login can do only what its
program needs.

| Login                           | Used by                                | Can read                                    | Can write                                                                         |
| ------------------------------- | -------------------------------------- | ------------------------------------------- | --------------------------------------------------------------------------------- |
| The collector's Google identity | Collector, and the database migrations | Everything                                  | Everything. It needs this to grant table rights without a password-holding admin. |
| `agent`                         | Forecast and agent jobs                | Every table                                 | Only the `agent` schema                                                           |
| `llm_station`                   | The agent's own SQL queries            | 9 views, each cut at the hour being decided | Nothing                                                                           |
| `web`                           | The activity dashboard                 | The 8 tables the dashboard shows            | Nothing. Every connection is read-only, with a 10-second limit per query.         |

The agent writes its own SQL, so its access is locked down 3 ways:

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
- **The dashboard.** It's public for the review. The code keeps it private unless a setting,
  `web_public`, is turned on. Search engines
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
5. **Agent:** `scripts/logins/agent_job_secrets.sh` makes its keys. Then
   `scripts/release/agent_job.sh` puts its CronJob on the cluster, after
   `scripts/release/deploy.sh --skip-collector` on the same commit. It always leaves the job
   paused.
6. **Dashboard:** `scripts/release/web_image.sh`, then a Terraform apply.

The step-by-step guides are in [`deploy/forecast-hourly/README.md`](deploy/forecast-hourly/README.md),
[`deploy/forecast-backfill/README.md`](deploy/forecast-backfill/README.md) and
[`src/velib/web/README.md`](src/velib/web/README.md).
