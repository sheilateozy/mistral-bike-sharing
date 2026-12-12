#!/usr/bin/env bash
# Build the light image, push it, run the database changes, then roll out the collector.
#
#   scripts/deploy.sh
#
# Needs: the cloud setup applied (`terraform -chdir=infra apply`), Docker running,
# jq, and gcloud signed in with the gke-gcloud-auth-plugin installed.
#
# Every project-specific value comes from `terraform output`. They are written to
# deploy/overlays/live/, which Git ignores, so no project name is ever committed.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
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
# Written by scripts/deploy.sh. Don't edit, don't commit (Git ignores this folder).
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

# Apply the objects of one step. With "checked", first ask the cluster to check
# them without changing anything (a server-side dry run), so a file the cluster
# would refuse stops the release before any part of that step is applied.
apply_step() {
  if [[ "${2:-}" == checked ]]; then
    kube apply -k deploy/overlays/live -l "velib/step=$1" --dry-run=server >/dev/null
  fi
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
apply_step setup

echo "==> Database changes (job migrate-${tag})"
# A job can't be changed once created. If this commit was deployed before, remove
# its old job and its pods first: running the same database changes twice does nothing.
kube -n velib delete job "migrate-${tag}" --ignore-not-found --cascade=foreground --wait
apply_step migrate checked
if ! wait_for_job "migrate-${tag}"; then
  echo "The database changes didn't finish. The job's last lines:" >&2
  kube -n velib logs "job/migrate-${tag}" --all-containers --tail=50 >&2 || true
  exit 1
fi

echo "==> Collector"
apply_step run checked
if ! kube -n velib rollout status deployment/collector --timeout=900s; then
  echo "The collector didn't come up. Its pods and their latest events:" >&2
  kube -n velib get pods -l app.kubernetes.io/name=collector -o wide >&2 || true
  kube -n velib get events --sort-by=.lastTimestamp | tail -n 20 >&2 || true
  exit 1
fi
kube -n velib get pods -l app.kubernetes.io/name=collector -o wide
