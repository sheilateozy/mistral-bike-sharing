# Forecast back-fill on the cluster

This folder runs the Timestral forecast back-fill (`velib.forecast.jobs.backfill`)
as a Kubernetes Job on the GKE cluster. It computes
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

The Job reuses two things the collector's release (`scripts/release/deploy.sh`) owns: the
`collector` service account and the `collector-config` settings (`DATABASE_URL`,
`RAW_BUCKET`, `INSTANCE_CONNECTION_NAME`). This folder doesn't list them as
resources, so applying or deleting the Job never changes them. The release names
the settings `collector-config-<hash>`; the script reads the current name from the
running collector.

Each `backfill` container asks for 3.5 CPUs, 8 GiB of memory and 2 GiB of disk.
The pods run only on nodes of the `forecast-backfill` compute class
(`computeclass.yaml`): e2-standard-8 machines (8 vCPU, 32 GB) with a 40 GB boot disk.

## Quota: why this node, and why 3.5 CPUs

Two of the project's regional quotas leave little room:

- **CPUs.** About 9 vCPU are free. The cluster's big node is already 92% requested,
  so the Job needs a new node. E2 machines count toward this quota, and one
  8-vCPU node fits; a second would not.
- **SSD_TOTAL_GB (250 GB).** The two existing nodes' 100 GB pd-balanced boot disks
  use 200 GB. A new node with Autopilot's default 100 GB boot disk would need 300 GB
  and fail to start. Autopilot allows only pd-balanced boot disks, but a custom
  compute class may set their size: 40 GB brings the total to 240 GB. That holds the
  node's system, the image (1.2 GB compressed) and the pods' 2 GiB of scratch
  space each.

An e2-standard-8 node offers about 7.91 CPUs to pods, and GKE's own per-node pods
(logging, metrics, networking) take about 0.55 of them. Two workers at 3.5 CPUs plus
their 0.1-CPU database helpers need 7.2, so both fit on the one node. With 4 CPUs
each (8.2) the second pod would wait for a second node the quota can't give.
`whenUnsatisfiable: DoNotScaleUp` keeps GKE from falling back to another machine
type: pods that can't get an e2-standard-8 wait (Pending) instead. Keep `--workers`
at 2 unless the quotas grow.

## What the node costs

A compute class that names a machine type switches Autopilot from billing the pods'
requests to billing the whole node: the VM, its disk, and an Autopilot management
premium on the node's CPUs, memory and disk
([GKE pricing](https://cloud.google.com/kubernetes-engine/pricing), "Autopilot
workloads that select specific hardware"). On-demand prices in Paris (europe-west9),
from Google's Cloud Billing catalog, 14 December 2026:

| Item | Per hour |
|---|---|
| e2-standard-8 VM: 8 vCPU at $0.025302, 32 GB at $0.003391 | $0.311 |
| 40 GB pd-balanced boot disk at $0.116 per GB-month | $0.006 |
| Autopilot premium: 8 vCPU at $0.00464, 32 GB at $0.00058, plus the disk's | $0.056 |
| Total | about $0.37 |

That is about $9 a day while the node runs, and at most about $18 for a run that
reaches the Job's two-day limit. The node is billed whether the pods are busy or
not, but only while it exists: GKE removes it once the Job's pods are gone (the Job
finished, failed or was deleted), usually within minutes.

## Run it

From the repo root, on a clean Git tree, after the collector is released:

```bash
scripts/release/forecast_backfill.sh --label nov-dec
```

`--workers` defaults to 2. `--first` defaults to 2026-11-19T23:00Z (midnight in
Paris on 20 November, the start of the back-fill window). `--last` defaults to the
last whole UTC hour minus one hour. Pass any of them to choose another. The script:

1. checks the arguments and that the tree has no uncommitted changes;
2. connects to the cluster and finds the collector's settings;
3. builds the `velib-forecast` image in Cloud Build, which pushes it to Artifact
   Registry, and keeps its digest (see "The image build" below);
4. writes `deploy/overlays/live-forecast-backfill/` (ignored by Git) with the image
   digest, the Job name `forecast-backfill-<commit>`, the worker count and the run's
   arguments;
5. checks the result with kubeconform;
6. for the compute class, then for the Job: asks the cluster for a dry run, prints
   the difference, and applies it. The compute class goes first, and the script
   waits until GKE reports it healthy, because the cluster refuses a Job (even in
   a dry run) that names a compute class it doesn't have yet.

## The image build

The image is built in Cloud Build. It holds PyTorch and
Timestral's 837 MB of weights: about 1.2 GB compressed. A local build also leaves
about 7 GB of Docker cache behind. `docker/forecast.cloudbuild.yaml`
runs `docker build` on `docker/forecast.Dockerfile` with BuildKit, and Cloud Build
pushes the result as `<image_repository>/forecast:<commit>`. The script reads the
pushed image's digest from the build's `results.images` and deploys that exact image.

`gcloud builds submit` uploads only what `docker/forecast.gcloudignore` lets
through: `pyproject.toml`, `uv.lock`, `src/` and the Dockerfile with its
`.dockerignore`.

Cost: the build runs on Cloud Build's default machine (e2-standard-2). According to
[Cloud Build pricing](https://cloud.google.com/build/pricing), each billing account
gets 2,500 build-minutes a month free on that machine, then $0.006 a minute. One
build takes about 5 to 15 minutes, so a run costs nothing unless the month's free
minutes are used up, and at most about $0.10 after that. The build's 30-minute
timeout caps a stuck build. Storing the image in Artifact Registry is billed
separately, at about $0.10 a GB a month beyond the first 0.5 GB.

`infra/build.tf` sets up what the build needs, and must be applied before the
first build:

- the Cloud Build API (`cloudbuild.googleapis.com`);
- the build's own service account, `velib-build`, with no key file. It may push
  to the `velib` image repository (`roles/artifactregistry.writer` on that
  repository only), write the build's log (`roles/logging.logWriter`, which
  `logging: CLOUD_LOGGING_ONLY` needs) and read the uploaded source
  (`roles/storage.objectViewer` on the source bucket only);
- the source bucket, `<project>-velib-build-source`. The script uploads to it with
  `--gcs-source-staging-dir`, so gcloud never creates its own
  `<project>_cloudbuild` bucket. Uploads are deleted after 7 days. Nothing in it
  can be made public.

The script passes the account and the bucket from `terraform output`
(`build_service_account`, `build_source_bucket`).

The person who runs the script needs, on top of what the cluster steps need:
permission to start builds (`roles/cloudbuild.builds.editor`), to act as
`velib-build` (`roles/iam.serviceAccountUser` on that account), to upload to the
source bucket (`roles/storage.objectCreator` on it) and to read the build's log
(`roles/logging.viewer`). The project's owner already has all of these, so
Terraform grants none of them.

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
scripts/release/forecast_backfill.sh --last <same as before> --label nov-dec
```

Pass the same `--last` the first run used: its default moves with the clock.

## Delete it

```bash
kubectl -n velib delete job forecast-backfill-<commit>
```

This stops every pod and removes the Job. The files already written stay in the
bucket, and GKE removes the node shortly after. The `forecast-backfill` compute
class stays: without pods it starts no node and costs nothing. To remove it too:

```bash
kubectl delete computeclass forecast-backfill
```

## Load the files

The Job only writes files. This loads them into `agent.forecast_runs` and
`agent.forecasts`, one clock per transaction:

```bash
uv run python -m velib.forecast.jobs.load_backfill --database-url-env VAR \
    --files gs://BUCKET/forecast-backfill/LABEL --label LABEL
```

Loading the same files again writes nothing new. The loader's docstring
(`src/velib/forecast/jobs/load_backfill.py`) has the other options.
