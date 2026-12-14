# Forecast back-fill on the cluster

This folder runs the Timestral forecast back-fill (`velib.agent.timestral.backfill`)
as a Kubernetes Job on the GKE cluster, instead of on a laptop. It computes
Timestral's forecasts for a range of past hourly clocks and writes one file per
model call to the raw bucket, under `forecast-backfill/<label>/`.

## How it works

The Job is an **Indexed Job**: Kubernetes starts N pods at once, numbered 0 to N-1.
Each pod gets its number as `JOB_COMPLETION_INDEX` and passes it to the command as
`--worker`, with `--workers N`. The command takes its own share of the clocks, so
no two pods compute the same one.

Each pod runs two containers:

- `backfill`, the command, from the `velib-forecast` image
  (`docker/forecast.Dockerfile`). Timestral's weights are baked into the image, so a
  pod doesn't download them and never calls the Hugging Face Hub.
- `cloud-sql-proxy`, the same database helper the collector uses. It logs in with
  the pod's Google identity (IAM login), so there is no database password anywhere.

The Job reuses two things the collector's release (`scripts/deploy.sh`) owns: the
`collector` service account and the `collector-config` settings (`DATABASE_URL`,
`RAW_BUCKET`, `INSTANCE_CONNECTION_NAME`). This folder doesn't list them as
resources, so applying or deleting the Job never changes them. The release names
the settings `collector-config-<hash>`; the script reads the current name from the
running collector.

Each pod asks for 4 CPUs, 8 GiB of memory and 2 GiB of disk. With the default 2
workers that is about 8.5 CPUs, which fits the project's CPU quota (about 9 free).

## Run it

From the repo root, on a clean Git tree, after the collector is released:

```bash
scripts/forecast_backfill.sh --workers 2 --first 2026-11-03T09:00Z --label nov-dec
```

`--last` defaults to the last whole UTC hour minus one hour; pass it to choose
another. The script:

1. checks the arguments and that the tree has no uncommitted changes;
2. connects to the cluster and finds the collector's settings;
3. builds the `velib-forecast` image for x86, pushes it, and keeps its digest;
4. writes `deploy/overlays/live-forecast-backfill/` (ignored by Git) with the image
   digest, the Job name `forecast-backfill-<commit>`, the worker count and the run's
   arguments;
5. checks the result with kubeconform, then asks the cluster for a dry run, prints
   the difference, and creates the Job.

`deploy/forecast-backfill/` alone is a template: its run settings are placeholders
that make the command stop at once, so always go through the script.

## Watch it

```bash
kubectl -n velib get pods -l app.kubernetes.io/name=forecast-backfill
kubectl -n velib logs -f -l app.kubernetes.io/name=forecast-backfill -c backfill
kubectl -n velib get job forecast-backfill-<commit>
```

The Job is done when every index has finished (`COMPLETIONS` shows `N/N`).
Kubernetes retries a failed index up to 3 times. A pod moved off its machine by an
Autopilot upgrade or scale-down is replaced without using up a retry. The Job is
stopped after two days, and deleted, with its pods, a day after it ends.

## Resume it

The command skips every file already in `forecast-backfill/<label>/`. A pod that
restarts carries on where it stopped. To start a stopped or failed Job again,
delete it and run the script again with the same `--first`, `--last` and `--label`:

```bash
kubectl -n velib delete job forecast-backfill-<commit>
scripts/forecast_backfill.sh --workers 2 --first 2026-11-03T09:00Z --last <same as before> --label nov-dec
```

Pass the same `--last` the first run used: its default moves with the clock.

## Delete it

```bash
kubectl -n velib delete job forecast-backfill-<commit>
```

This stops every pod and removes the Job. The files already written stay in the
bucket.
