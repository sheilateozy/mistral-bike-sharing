# Live hourly forecast on the cluster

This folder runs the live hourly forecast (`velib.forecast.jobs.hourly`) as a
Kubernetes CronJob. At 8 minutes past every hour, one pod forecasts the
development ten for the hour that has just ended: bikes available, pick-ups and
returns, 3 hours ahead, at all 21 levels. It saves one live run in
`agent.forecast_runs` and its 1,890 rows in `agent.forecasts`.

The schedule ends with the take-home week: the last run starts at 23:08 Paris time
on Friday 18 December 2026. To run longer, widen the days in `cronjob.yaml`. The
collectors stop two hours later (`deploy/base/collector-stop.yaml`), and without
them there are no new hours to forecast.

## One hour, step by step

1. **8 past.** The CronJob starts a Job, and GKE starts an e2-standard-4 node for
   its pod (the `forecast-hourly` compute class, `computeclass.yaml`). The image
   holds Timestral's weights, so the pod never calls the Hugging Face Hub.
2. **Waits for the hour.** The command checks every 15 seconds for the
   `station_hourly` row ending at the clock of each of the ten stations. The
   collector builds that hour at about 7.5 minutes past, so the pod starts just
   after; it is ready about 2 minutes later.
3. **Forecasts and saves.** One run row and its forecast rows go in one
   transaction, so a reader never sees half an hour.
4. **After.** The pod ends. The agent job (`deploy/agent-job/`) runs on the same node
   from 8 past, so GKE removes the node some minutes after both pods have ended.

## When something goes wrong

| What happens | What the job does |
|---|---|
| Some of the ten still lack their hour at 20 past | Forecasts the stations that have it and lists the others in `settings.missing_stations`. |
| None of the ten has its hour by 20 past | Saves the run with status `failed` and `settings.missed = "no_hourly_rows"`. No forecast rows. |
| The forecast is still running at 35 past | Saves the run as `failed`, `settings.missed = "timeout"`. |
| The container crashes, or its machine dies | The Job starts a new pod, up to 2 more times (`backoffLimit: 2`). A pod pushed off its machine by GKE doesn't use up a retry. |
| A try finds the hour already saved | Does nothing. So no hour is ever written twice, and a missed hour is never filled in later. |
| Every try crashed, or the start was more than 5 minutes late | No run row for that clock. That counts as missed too. |
| Any try still going at 36 past | Kubernetes stops it (`activeDeadlineSeconds: 1680` from the start at 8 past). |

`concurrencyPolicy: Forbid` keeps an hour from overlapping the next.

## Database

The command logs in as `agent` (role `agent_rw`: reads every table, writes only
schema `agent`), with one connection and a one-minute statement limit. Its
password lives in Secret Manager; `scripts/logins/agent_db_secret.sh` (run by
`scripts/release/forecast_hourly.sh`) puts it into the Kubernetes Secret `velib-db-agent`
(key `password`) without printing it, and refuses to make or keep an empty one.
The pod reads it from there. The `cloud-sql-proxy` sidecar reaches the database with
the collector's Google identity but without automatic IAM login, so the agent's
password is what logs in. Live runs are labelled `hourly` with `run_kind = live`;
the back-filled ones are `replay`. Their run ids differ, so the two never mix.

## Putting it live, pausing, removing

`scripts/release/forecast_hourly.sh` builds the image in Cloud Build from the current
commit, writes the overlay (`deploy/overlays/live-forecast-hourly/`, ignored by
Git), checks it, and applies the compute class, then the CronJob. Migration
`d4628aaecff8` must be applied first: without it the database refuses the 21 levels.

```bash
kubectl -n velib patch cronjob forecast-hourly -p '{"spec":{"suspend":true}}'   # pause
kubectl -n velib delete cronjob forecast-hourly                                 # remove
```

Runs already saved stay in the database either way.

## Running past days again

`scripts/runs/dev_day.sh agent DAY` runs one development day, 5 to 11 December. First it
asks the database which of the day's forecasts are missing. It makes only those, in a copy
of this CronJob's pod. Then it runs the day's hours in a copy of the agent job's pod. Both
save replays under the label `dev-day-DAY`. `scripts/runs/dev_day.sh week` runs all seven
days at once in one pod (`velib.evals.days`), under `dev-v3-DAY`. It makes no forecasts,
so each day's must be saved first. Both need the agent-job CronJob paused. The login the agent's own SQL runs under can't read
forecasts or past decisions (revision `a7d35c1e9f48`), so a live run never sees them.

## Every Job needs a small-disk compute class

The project's SSD_TOTAL_GB quota is 250 GB and can't be raised. Autopilot's default
nodes (two) use 200 GB of it, a 100 GB pd-balanced boot disk each, and at least
one of them always stays: GKE's own system pods (kube-dns, metrics-server and others) live on them
and can't move to a custom compute class, whose nodes carry a `cloud.google.com/compute-class`
taint. A pod that names no compute class may get a new default node, which needs
another 100 GB and is refused.

So any new Job or CronJob must name a compute class with a small boot disk, like
this one (`computeclass.yaml`, 40 GB), in its `nodeSelector`. Even then only one
such node fits at a time (200 + 40 = 240; a second makes 280), so a job must not need
its own node while the hourly forecast's node exists: from about 8 past until this
pod and the agent job's pod have both ended and GKE has removed the node. At worst
that is some minutes after 40 past, when the agent job's 32-minute limit ends. A pod
may instead run with no compute class if it fits on the default nodes already there,
as `scripts/runs/dev_day.sh week` does.
