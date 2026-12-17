#!/usr/bin/env bash
# Build the light image, push it, run the database changes, then roll out the collector.
#
#   scripts/release/deploy.sh [--skip-collector]
#
# With --skip-collector it builds and pushes the image and runs the database
# changes, but never previews, applies or waits on the collector's step: the
# running collectors keep their image and are not restarted (nor started again
# if they were stopped). Use it when only other code changed, such as the hourly
# agent job's, which runs this same image. Afterwards deploy/overlays/live/ names
# the new image: a hand-run `kubectl apply -k deploy/overlays/live` without a
# `-l velib/step=...` selector would then roll the collector onto it, and start
# it again if it was stopped. Apply that folder only through this script.
#
# Needs: the cloud setup applied (`terraform -chdir=infra apply`), Docker running,
# jq, kubeconform, and gcloud signed in with the gke-gcloud-auth-plugin installed.
#
# Before each step changes the cluster, the script checks the files against the
# Kubernetes API's rules, asks the cluster to check them too (a dry run), and
# prints what would change. Any error stops the release there.
#
# Every project-specific value comes from `terraform output`. They are written to
# deploy/overlays/live/, which Git ignores, so no project name is ever committed.
set -euo pipefail

skip_collector=false
if (($# == 1)) && [[ "$1" == --skip-collector ]]; then
  skip_collector=true
elif (($# > 0)); then
  echo "Usage: scripts/release/deploy.sh [--skip-collector]" >&2
  exit 2
fi

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# The image is named after the commit it was built from, so it must match that commit.
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Commit or remove your changes first: the image is tagged with the Git commit." >&2
  exit 1
fi
tag="$(git rev-parse --short HEAD)"

output() {
  terraform -chdir=infra output -raw "$1"
}

project_id="$(output project_id)"
region="$(output region)"
cluster="$(output cluster_name)"
image="$(output image_repository)/light"
bucket="$(output raw_bucket)"
service_account="$(output collector_service_account)"
connection_name="$(output database_connection_name)"
database="$(output database_name)"
database_user="$(output collector_database_user)"

echo "==> Building and pushing the image (tag ${tag})"
gcloud auth configure-docker "${region}-docker.pkg.dev" --quiet
metadata="$(mktemp)"
trap 'rm -f "$metadata"' EXIT
# The cluster's machines are x86, whatever this computer is. Without the build
# record ("provenance") the push is one plain image, so the digest below names
# that image itself and not a list wrapped around it.
docker buildx build \
  --platform linux/amd64 \
  --provenance=false \
  --file docker/light.Dockerfile \
  --tag "${image}:${tag}" \
  --metadata-file "$metadata" \
  --push \
  .
# Deploy the exact bytes that were just pushed, not whatever the tag points to later.
digest="$(jq -r '."containerimage.digest"' "$metadata")"
if [[ "$digest" != sha256:* ]]; then
  echo "The build didn't report an image digest." >&2
  exit 1
fi

echo "==> Writing deploy/overlays/live/"
mkdir -p deploy/overlays/live
cat >deploy/overlays/live/kustomization.yaml <<EOF
# Written by scripts/release/deploy.sh. Don't edit, don't commit (Git ignores this folder).
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../base

images:
  - name: velib-light
    newName: ${image}
    digest: ${digest}

configMapGenerator:
  - name: collector-config
    namespace: velib
    behavior: merge
    literals:
      - DATABASE_URL=postgresql+psycopg://${database_user//@/%40}@127.0.0.1:5432/${database}
      - RAW_BUCKET=${bucket}
      - INSTANCE_CONNECTION_NAME=${connection_name}

patches:
  - target:
      kind: ServiceAccount
      name: collector
    patch: |-
      - op: add
        path: /metadata/annotations
        value:
          iam.gke.io/gcp-service-account: ${service_account}
  - target:
      kind: Job
      name: migrate
    patch: |-
      - op: replace
        path: /metadata/name
        value: migrate-${tag}
EOF

echo "==> Checking the files against the Kubernetes API's rules"
kubectl kustomize deploy/overlays/live | kubeconform -strict -summary -

echo "==> Connecting to the cluster"
# kubectl logs in through Google's plugin, which gcloud installs next to itself
# and not always on the PATH.
PATH="$(gcloud info --format='value(installation.sdk_root)')/bin:${PATH}"
export PATH
gcloud container clusters get-credentials "$cluster" \
  --location "$region" --project "$project_id" --dns-endpoint
# get-credentials just made this cluster the current one. Remember its name and
# pass it on every call, so a different default can't receive this release.
context="$(kubectl config current-context)"

kube() {
  kubectl --context "$context" "$@"
}

# Before a step changes anything: ask the cluster to check its objects (a
# server-side dry run saves nothing), then print what the step would change.
# A file the cluster would refuse stops the release before any of it is applied.
preview_step() {
  local found=0
  kube apply -k deploy/overlays/live -l "velib/step=$1" --dry-run=server >/dev/null
  echo "--- what step \"$1\" changes in the cluster (nothing printed = no change):"
  # diff ends with 1 when it found differences, and with more than 1 on an error.
  kube diff -k deploy/overlays/live -l "velib/step=$1" || found=$?
  if ((found > 1)); then
    echo "The cluster couldn't compare step \"$1\"." >&2
    exit 1
  fi
  echo "---"
}

apply_step() {
  kube apply -k deploy/overlays/live -l "velib/step=$1"
}

# Wait for the migration job to end, well or badly. `kubectl wait` can only watch
# for one of the two, and would sit out its whole timeout on the other.
wait_for_job() {
  local job="$1" deadline=$((SECONDS + 900)) ended
  while true; do
    ended="$(kube -n velib get job "$job" \
      -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type}{" "}{end}')"
    case "$ended" in
      *Complete*) return 0 ;;
      *Failed*) return 1 ;;
    esac
    if ((SECONDS >= deadline)); then
      return 1
    fi
    sleep 5
  done
}

echo "==> Namespace, identity and settings"
# On the very first release the namespace doesn't exist yet, and the cluster
# can't check objects for a namespace it doesn't have.
# `--ignore-not-found` prints nothing for a missing namespace; any other failure
# (no access, no network) still stops the release here.
namespace="$(kube get namespace velib --ignore-not-found -o name)"
if [[ -n "$namespace" ]]; then
  preview_step setup
else
  echo "First release: no velib namespace yet, so there is nothing to compare with."
fi
apply_step setup

echo "==> Database changes (job migrate-${tag})"
# A job can't be changed once created. If this commit was deployed before, remove
# its old job and its pods first: running the same database changes twice does nothing.
kube -n velib delete job "migrate-${tag}" --ignore-not-found --cascade=foreground --wait
preview_step migrate
apply_step migrate
if ! wait_for_job "migrate-${tag}"; then
  echo "The database changes didn't finish. The job's last lines:" >&2
  kube -n velib logs "job/migrate-${tag}" --all-containers --tail=50 >&2 || true
  exit 1
fi

if [[ "$skip_collector" == true ]]; then
  echo "==> Collector left as it is (--skip-collector)"
  exit 0
fi

echo "==> Collector"
# collector.yaml names no copy count (its comment says why), so a new Deployment
# would start with Kubernetes' default of one. Later releases keep the count.
deployed="$(kube -n velib get deployment collector --ignore-not-found -o name)"
preview_step run
apply_step run
if [[ -z "$deployed" ]]; then
  kube -n velib scale deployment/collector --replicas=2
fi
if ! kube -n velib rollout status deployment/collector --timeout=900s; then
  echo "The collector didn't come up. Its pods and their latest events:" >&2
  kube -n velib get pods -l app.kubernetes.io/name=collector -o wide >&2 || true
  kube -n velib get events --sort-by=.lastTimestamp | tail -n 20 >&2 || true
  exit 1
fi
kube -n velib get pods -l app.kubernetes.io/name=collector -o wide
