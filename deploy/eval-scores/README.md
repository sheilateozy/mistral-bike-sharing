# Hourly score writer for the live set

This folder runs `python -m velib.agent.evals --write-scores --live` as a Kubernetes
CronJob at 38 minutes past every hour (UTC). Each run scores the live set's saved
runs and days and writes `move_saves` and `day_saves_so_far` to `agent.evals`,
which the activity page reads.

## One hour, step by step

1. **About 7.5 past.** The collector builds the hour that ended at the top of the
   hour. It rebuilds that hour's last 15-minute mark at 15 past, in case a raw file
   landed late.
2. **8 to 36 past.** The agent job saves the hour's decisions. It is stopped at 36
   past at the latest.
3. **38 past.** This CronJob starts one pod on the forecast's machine (compute class
   `forecast-hourly`). The pod scores the whole live set again and replaces its
   rows. The new hour's rows are written for the first time; any row an earlier run
   wrote before the collector's rebuild is replaced.
4. **By 51 past.** The run is stopped if it is still going (`activeDeadlineSeconds`).

## When something goes wrong

| What happens | What the job does |
|---|---|
| The pod fails | One more try (`backoffLimit: 1`). |
| Both tries fail, or the start is more than 5 minutes late | Nothing written this hour. The next run scores the whole set, so it writes this hour's rows too. |
| A run is still going when the next is due | The next is skipped (`concurrencyPolicy: Forbid`). |
| The pod is pushed off its machine by GKE | Its replacement doesn't use up the retry. |

## Database

The command logs in as `agent` (role `agent_rw`: reads every table, writes only
schema `agent`) through the `cloud-sql-proxy` sidecar, with the password from the
Kubernetes Secret `velib-db-agent` (`scripts/agent_db_secret.sh`). It writes only
`agent.evals`.

## Putting it live, pausing, removing

In order, each step only after the one before it worked:

1. Migration `3da93b6ccdc7` (the `agent.evals` table) applied on live.
2. The `velib-light` image built in Cloud Build from a commit with this folder.
3. A live overlay (ignored by Git) for this folder, like the agent job's: image
   digest, the collector settings' real name, `DATABASE_NAME`. Render it and check
   it (`kubectl kustomize`, `kubectl apply --dry-run=server`, `kubectl diff`).
4. `kubectl apply -k` the overlay. The compute class `forecast-hourly` must exist.
5. First run: start one by hand,
   `kubectl -n velib create job --from=cronjob/eval-scores eval-scores-first`, then
   `kubectl -n velib logs job/eval-scores-first -c eval-scores`. Expect one
   `eval_scores_written` line with `run_kind: live` and a row count.
6. To see it worked: in `agent.evals`, the newest `day_saves_so_far` row for
   `run_kind = 'live'` has the last hour's clock, and its `created_at` is from this
   run.

```bash
kubectl -n velib patch cronjob eval-scores -p '{"spec":{"suspend":true}}'   # pause
kubectl -n velib delete cronjob eval-scores                                 # remove
```

Rows already written stay in `agent.evals` either way.
