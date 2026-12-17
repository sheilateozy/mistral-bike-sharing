#!/usr/bin/env bash
# Put the hourly agent job, and the last score write after its week, on the cluster
# from this commit, always paused. No agent run starts from this command.
#
#   scripts/release/deploy.sh --skip-collector
#   scripts/release/agent_job.sh
#
# The first command builds this commit's light image and runs the database changes. This
# one then points both CronJobs at that image, so it refuses an overlay written for
# another commit. The cluster must hold their Secrets (scripts/logins/agent_db_secret.sh
# and agent_job_secrets.sh). Needs jq, kubeconform, and gcloud signed in with the
# gke-gcloud-auth-plugin installed.
#
# It leaves agent-job paused even if it was running, and prints how to start it.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

if (($# > 0)); then
  sed -n '5,6p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Commit or remove your changes first: the image is tagged with the Git commit." >&2
  exit 1
fi
tag="$(git rev-parse --short HEAD)"
release=deploy/overlays/live/kustomization.yaml
overlay=deploy/overlays/live-agent-job
if ! grep -qx "        value: migrate-${tag}" "$release" 2>/dev/null; then
  echo "Run scripts/release/deploy.sh --skip-collector on this commit first." >&2
  exit 1
fi
image="$(sed -n 's/^    newName: //p' "$release")"
digest="$(sed -n 's/^    digest: //p' "$release")"

output() {
  terraform -chdir=infra output -raw "$1"
}

project_id="$(output project_id)"
region="$(output region)"
cluster="$(output cluster_name)"
database="$(output database_name)"

echo "==> Connecting to the cluster"
PATH="$(gcloud info --format='value(installation.sdk_root)')/bin:${PATH}"
export PATH
gcloud container clusters get-credentials "$cluster" \
  --location "$region" --project "$project_id" --dns-endpoint
# Passed on every call, so a different default cluster can't receive the CronJobs.
context="$(kubectl config current-context)"
kube() {
  kubectl --context "$context" -n velib "$@"
}

# The release names its settings `collector-config-<hash of the values>`: use the ones
# the running collector uses.
settings="$(kube get deployment collector --ignore-not-found \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="collector")].envFrom[0].configMapRef.name}')"
if [[ "$settings" != collector-config-* ]]; then
  echo "No running collector to take the settings from: release it first with scripts/release/deploy.sh." >&2
  exit 1
fi

echo "==> Writing ${overlay}/"
mkdir -p "$overlay"
cat >"${overlay}/kustomization.yaml" <<EOF
# Written by scripts/release/agent_job.sh. Don't edit, don't commit (Git ignores this folder).
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../agent-job

images:
  - name: velib-light
    newName: ${image}
    digest: ${digest}

patches:
  - patch: |-
      apiVersion: batch/v1
      kind: CronJob
      metadata:
        name: agent-job
        namespace: velib
      spec:
        suspend: true
EOF
# Both CronJobs take the same two settings. Lists of containers and env merge by name.
for job in agent-job:agent agent-final-scores:scores; do
  cat >>"${overlay}/kustomization.yaml" <<EOF
  - patch: |-
      apiVersion: batch/v1
      kind: CronJob
      metadata:
        name: ${job%:*}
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
                  - name: ${job#*:}
                    env:
                      - name: DATABASE_NAME
                        value: "${database}"
EOF
done

echo "==> Checking the files against the Kubernetes API's rules"
kubectl kustomize "$overlay" | kubeconform -strict -summary -

# Ask the cluster to check them (a server dry run saves nothing), then print what changes.
kube apply -k "$overlay" --dry-run=server >/dev/null
echo "--- what changes in the cluster (nothing printed = no change):"
found=0
kube diff -k "$overlay" || found=$?
# diff ends with 1 when it found differences, and with more than 1 on an error.
if ((found > 1)); then
  echo "The cluster couldn't compare the CronJobs." >&2
  exit 1
fi
echo "---"
kube apply -k "$overlay"

if [[ "$(kube get cronjob agent-job -o jsonpath='{.spec.suspend}')" != true ]]; then
  echo "agent-job isn't paused. Pause it now:" >&2
  echo "  kubectl -n velib patch cronjob agent-job -p '{\"spec\":{\"suspend\":true}}'" >&2
  exit 1
fi

cat <<EOF

Done, image ${tag}. agent-job is paused. To start the live hours:
  kubectl -n velib patch cronjob agent-job -p '{"spec":{"suspend":false}}'
EOF
