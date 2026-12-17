#!/usr/bin/env bash
# Build the forecast image in Cloud Build, then start the forecast back-fill on the cluster.
#
#   scripts/release/forecast_backfill.sh --label nov-dec [--workers 2] \
#     [--first 2026-11-19T23:00Z] [--last 2026-12-14T05:00Z]
#
#   --workers N  pods that run at once, each on 3.5 CPUs (default 2: both fit the one
#                e2-standard-8 node the CPU quota allows; see the README)
#   --first T    the first clock, a whole UTC hour (default 2026-11-19T23:00Z, 00:00 in Paris on 20 November)
#   --last T     the last clock (default: the last whole UTC hour, minus one hour)
#   --label L    the run's folder in the raw bucket: forecast-backfill/L/
#
# Needs: the collector released (scripts/release/deploy.sh), infra/build.tf applied (the
# Cloud Build API, the build's service account and its source bucket), jq,
# kubeconform, python3, and gcloud signed in with the gke-gcloud-auth-plugin
# installed. No local Docker.
#
# Before the Job is created, the script checks it against the Kubernetes API's
# rules, asks the cluster to check it too (a dry run), and prints what would change.
# Any error stops it there. The Job's settings are written to
# deploy/overlays/live-forecast-backfill/, which Git ignores, so no project name is
# ever committed. deploy/forecast-backfill/README.md says how to watch, resume and
# delete a run.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

usage() {
  sed -n '3,11p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

hour_pattern='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00Z$'
workers=2
# Midnight in Paris on 20 November 2026: the start of the back-fill window.
first=2026-11-19T23:00Z
last=""
label=""
while (($# > 0)); do
  if (($# < 2)); then
    usage
  fi
  case "$1" in
    --workers) workers="$2" ;;
    --first) first="$2" ;;
    --last) last="$2" ;;
    --label) label="$2" ;;
    *) usage ;;
  esac
  shift 2
done

if [[ -z "$last" ]]; then
  # The newest hour may still be arriving in the database, so stop one hour before it.
  last="$(python3 -c 'import datetime as d; n = d.datetime.now(d.UTC).replace(minute=0, second=0, microsecond=0) - d.timedelta(hours=1); print(n.strftime("%Y-%m-%dT%H:00Z"))')"
fi
if [[ ! "$workers" =~ ^[1-9][0-9]*$ ]]; then
  echo "--workers must be a whole number above 0." >&2
  exit 2
fi
if [[ ! "$first" =~ $hour_pattern || ! "$last" =~ $hour_pattern ]]; then
  echo "--first and --last must be whole UTC hours, such as 2026-11-19T23:00Z." >&2
  exit 2
fi
if [[ "$first" > "$last" ]]; then
  echo "--first (${first}) comes after --last (${last})." >&2
  exit 2
fi
# The label is a folder name in the bucket: keep it to letters, digits and dashes.
if [[ ! "$label" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]]; then
  echo "--label is required: lowercase letters, digits and dashes, such as nov-dec." >&2
  exit 2
fi

# The image is named after the commit it was built from, so it must match that commit.
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Commit or remove your changes first: the image is tagged with the Git commit." >&2
  exit 1
fi
tag="$(git rev-parse --short HEAD)"
commit="$(git rev-parse HEAD)"
job="forecast-backfill-${tag}"
overlay=deploy/overlays/live-forecast-backfill

output() {
  terraform -chdir=infra output -raw "$1"
}

project_id="$(output project_id)"
region="$(output region)"
cluster="$(output cluster_name)"
image="$(output image_repository)/forecast"
build_account="$(output build_service_account)"
build_source_bucket="$(output build_source_bucket)"

echo "==> Connecting to the cluster"
# kubectl logs in through Google's plugin, which gcloud installs next to itself
# and not always on the PATH.
PATH="$(gcloud info --format='value(installation.sdk_root)')/bin:${PATH}"
export PATH
gcloud container clusters get-credentials "$cluster" \
  --location "$region" --project "$project_id" --dns-endpoint
# get-credentials just made this cluster the current one. Remember its name and
# pass it on every call, so a different default can't receive this Job.
context="$(kubectl config current-context)"

kube() {
  kubectl --context "$context" "$@"
}

# The release names its settings `collector-config-<hash of the values>`, and the
# hash changes when they do. Use the ones the running collector uses.
settings="$(kube -n velib get deployment collector --ignore-not-found \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="collector")].envFrom[0].configMapRef.name}')"
if [[ "$settings" != collector-config-* ]]; then
  echo "No running collector to take the settings from: release it first with scripts/release/deploy.sh." >&2
  exit 1
fi

# A Job can't be changed once created, and deleting a running back-fill here would
# throw away its work in progress. Say how to resume instead.
if [[ -n "$(kube -n velib get job "$job" --ignore-not-found -o name)" ]]; then
  echo "Job ${job} already exists for this commit. To start it again (finished clocks are skipped):" >&2
  echo "  kubectl -n velib delete job ${job}" >&2
  echo "then run this script again with the same --first, --last and --label." >&2
  exit 1
fi

echo "==> Building and pushing the image in Cloud Build (tag ${tag})"
# Cloud Build's machines are x86 like the cluster's, so the image needs no
# platform flag. Only the files docker/forecast.gcloudignore lets through are
# uploaded, to the bucket infra/build.tf keeps for them, and the build runs as
# the service account set up there. Started in the background, so its log can be
# followed and its result read separately below.
build_id="$(gcloud builds submit \
  --project "$project_id" \
  --config docker/forecast.cloudbuild.yaml \
  --ignore-file docker/forecast.gcloudignore \
  --service-account "$build_account" \
  --gcs-source-staging-dir "gs://${build_source_bucket}/source" \
  --substitutions "_IMAGE=${image}:${tag}" \
  --async \
  --format 'value(id)' \
  .)"
echo "Cloud Build ${build_id}:"
gcloud builds log "$build_id" --project "$project_id" --stream
build="$(gcloud builds describe "$build_id" --project "$project_id" --format json)"
status="$(jq -r '.status' <<<"$build")"
if [[ "$status" != SUCCESS ]]; then
  echo "Cloud Build ${build_id} ended with ${status}; nothing was started." >&2
  exit 1
fi
# Run the exact bytes that were just pushed, not whatever the tag points to later.
digest="$(jq -r --arg name "${image}:${tag}" \
  '.results.images[]? | select(.name == $name) | .digest' <<<"$build")"
if [[ "$digest" != sha256:* ]]; then
  echo "Cloud Build ${build_id} didn't report the image's digest." >&2
  exit 1
fi

echo "==> Writing ${overlay}/"
mkdir -p "$overlay"
cat >"${overlay}/kustomization.yaml" <<EOF
# Written by scripts/release/forecast_backfill.sh. Don't edit, don't commit (Git ignores this folder).
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../forecast-backfill

images:
  - name: velib-forecast
    newName: ${image}
    digest: ${digest}

patches:
  # Patches run in order, and this one finds the Job by its name in the base, so it
  # comes before the rename below. Lists of containers and env are merged by name.
  - patch: |-
      apiVersion: batch/v1
      kind: Job
      metadata:
        name: forecast-backfill
        namespace: velib
      spec:
        template:
          spec:
            initContainers:
              - name: cloud-sql-proxy
                env:
                  - name: INSTANCE_CONNECTION_NAME
                    valueFrom:
                      configMapKeyRef:
                        name: ${settings}
            containers:
              - name: backfill
                env:
                  - name: DATABASE_URL
                    valueFrom:
                      configMapKeyRef:
                        name: ${settings}
                  - name: RAW_BUCKET
                    valueFrom:
                      configMapKeyRef:
                        name: ${settings}
                  - name: BACKFILL_FIRST
                    value: "${first}"
                  - name: BACKFILL_LAST
                    value: "${last}"
                  - name: BACKFILL_LABEL
                    value: "${label}"
                  - name: BACKFILL_WORKERS
                    value: "${workers}"
                  - name: BACKFILL_COMMIT
                    value: "${commit}"
  - target:
      kind: Job
      name: forecast-backfill
    patch: |-
      - op: replace
        path: /metadata/name
        value: ${job}
      - op: replace
        path: /spec/completions
        value: ${workers}
      - op: replace
        path: /spec/parallelism
        value: ${workers}
EOF

echo "==> Checking the files against the Kubernetes API's rules"
# The ComputeClass isn't a built-in kind: its rules come from the same catalog of
# custom resource schemas the commit checks use (scripts/check_infra.py).
kubectl kustomize "$overlay" | kubeconform -strict -summary \
  -schema-location default \
  -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
  -

# Before a step changes anything: ask the cluster to check its objects (a server
# dry run saves nothing), then print what the step would change.
preview_step() {
  local found=0
  kube apply -k "$overlay" -l "velib/step=$1" --dry-run=server >/dev/null
  echo "--- what step \"$1\" changes in the cluster (nothing printed = no change):"
  # diff ends with 1 when it found differences, and with more than 1 on an error.
  kube diff -k "$overlay" -l "velib/step=$1" || found=$?
  if ((found > 1)); then
    echo "The cluster couldn't compare step \"$1\"." >&2
    exit 1
  fi
  echo "---"
}

# The compute class goes first, for real: the cluster refuses a Job (even in a dry
# run) that names a compute class it doesn't have yet.
echo "==> Compute class forecast-backfill (the node the pods run on)"
preview_step compute-class
kube apply -k "$overlay" -l velib/step=compute-class
kube wait --for=condition=Health=True computeclass/forecast-backfill --timeout=120s

echo "==> Starting job ${job}: ${workers} workers, clocks ${first} to ${last}, label ${label}"
preview_step backfill
kube apply -k "$overlay" -l velib/step=backfill

cat <<EOF

Started. To watch it:
  kubectl -n velib get pods -l app.kubernetes.io/name=forecast-backfill
  kubectl -n velib logs -f -l app.kubernetes.io/name=forecast-backfill -c backfill --max-log-requests ${workers}
  kubectl -n velib get job ${job}
To stop it and remove its pods (the files already written stay in the bucket):
  kubectl -n velib delete job ${job}
GKE removes the node once the pods are gone. The compute class stays; it costs
nothing without pods.
EOF
