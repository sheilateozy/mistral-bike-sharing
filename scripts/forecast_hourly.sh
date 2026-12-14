#!/usr/bin/env bash
# Build the forecast image in Cloud Build, then put the live hourly forecast
# CronJob on the cluster (or move it to this commit).
#
#   scripts/forecast_hourly.sh
#
# Needs: the collector released (scripts/deploy.sh) with migration d4628aaecff8
# applied, infra/build.tf and infra/logins.tf applied (the Cloud Build API, the
# build's service account and source bucket; the `agent` login and its password
# in Secret Manager), jq, kubeconform, python3, and gcloud signed in, able to read
# that secret, with the gke-gcloud-auth-plugin installed. No local Docker.
#
# Before anything is applied, the script checks the objects against the
# Kubernetes API's rules, asks the cluster to check them too (a dry run), and
# prints what would change. Any error stops it there. The settings go to
# deploy/overlays/live-forecast-hourly/, which Git ignores, so no project name is
# ever committed. deploy/forecast-hourly/README.md says how to watch, pause and
# remove it.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

if (($# > 0)); then
  sed -n '3,6p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi

# The image is named after the commit it was built from, so it must match that commit.
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Commit or remove your changes first: the image is tagged with the Git commit." >&2
  exit 1
fi
tag="$(git rev-parse --short HEAD)"
commit="$(git rev-parse HEAD)"
overlay=deploy/overlays/live-forecast-hourly
# Also read by the agent job: keep in step with velib.agent.timestral.hourly.SECRET_NAME.
secret_name=velib-db-agent
# The key inside it that holds the password.
secret_key="password"

output() {
  terraform -chdir=infra output -raw "$1"
}

project_id="$(output project_id)"
region="$(output region)"
cluster="$(output cluster_name)"
image="$(output image_repository)/forecast"
build_account="$(output build_service_account)"
build_source_bucket="$(output build_source_bucket)"
database="$(output database_name)"
agent_secret="$(terraform -chdir=infra output -json login_password_secrets | jq -r .agent)"

echo "==> Connecting to the cluster"
# kubectl logs in through Google's plugin, which gcloud installs next to itself
# and not always on the PATH.
PATH="$(gcloud info --format='value(installation.sdk_root)')/bin:${PATH}"
export PATH
gcloud container clusters get-credentials "$cluster" \
  --location "$region" --project "$project_id" --dns-endpoint
# get-credentials just made this cluster the current one. Remember its name and
# pass it on every call, so a different default can't receive the CronJob.
context="$(kubectl config current-context)"

kube() {
  kubectl --context "$context" "$@"
}

# The release names its settings `collector-config-<hash of the values>`, and the
# hash changes when they do. Use the ones the running collector uses.
settings="$(kube -n velib get deployment collector --ignore-not-found \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="collector")].envFrom[0].configMapRef.name}')"
if [[ "$settings" != collector-config-* ]]; then
  echo "No running collector to take the settings from: release it first with scripts/deploy.sh." >&2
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
  echo "Cloud Build ${build_id} ended with ${status}; nothing was applied." >&2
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
# Written by scripts/forecast_hourly.sh. Don't edit, don't commit (Git ignores this folder).
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../forecast-hourly

images:
  - name: velib-forecast
    newName: ${image}
    digest: ${digest}

patches:
  # Lists of containers and env are merged by name.
  - patch: |-
      apiVersion: batch/v1
      kind: CronJob
      metadata:
        name: forecast-hourly
        namespace: velib
      spec:
        jobTemplate:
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
                  - name: forecast
                    env:
                      - name: DATABASE_NAME
                        value: "${database}"
                      - name: FORECAST_COMMIT
                        value: "${commit}"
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

# The agent login's password goes from Secret Manager straight into a Kubernetes
# Secret, through a pipe: it is never printed, put on a command line or written to
# a file, and Terraform never sees it. An existing Secret is kept.
echo "==> Secret ${secret_name} (the agent login's password)"
if [[ -n "$(kube -n velib get secret "$secret_name" --ignore-not-found -o name)" ]]; then
  echo "Kept the existing Secret. After a password change, delete it and run this again:"
  echo "  kubectl -n velib delete secret ${secret_name}"
else
  gcloud secrets versions access latest --project "$project_id" --secret "$agent_secret" \
    | kube -n velib create secret generic "$secret_name" --from-file="${secret_key}=/dev/stdin"
  kube -n velib label secret "$secret_name" app.kubernetes.io/part-of=velib-agent
fi

# The compute class goes first, for real: the cluster refuses a CronJob (even in
# a dry run) that names a compute class it doesn't have yet.
echo "==> Compute class forecast-hourly (the node the pod runs on)"
preview_step compute-class
kube apply -k "$overlay" -l velib/step=compute-class
kube wait --for=condition=Health=True computeclass/forecast-hourly --timeout=120s

echo "==> CronJob forecast-hourly, image ${tag}"
preview_step forecast-hourly
kube apply -k "$overlay" -l velib/step=forecast-hourly

cat <<EOF

Done. The first run starts at 8 minutes past the next hour (UTC). To watch it:
  kubectl -n velib get cronjob forecast-hourly
  kubectl -n velib get jobs,pods -l app.kubernetes.io/name=forecast-hourly
  kubectl -n velib logs -l app.kubernetes.io/name=forecast-hourly -c forecast --tail 50
To pause it (runs already saved stay):
  kubectl -n velib patch cronjob forecast-hourly -p '{"spec":{"suspend":true}}'
EOF
