#!/usr/bin/env bash
# Finish and prove the two extra database logins the hourly design uses, "agent" and
# "llm_station".
#
#   scripts/logins/check_logins.sh
#
# Run it after the roles migrations have run and `terraform apply` has created the
# logins. It is safe to run again. It opens a `kubectl port-forward` to the
# database proxy inside a collector pod (the database has no public address),
# reads each password from Secret Manager, and then:
#
#   1. sets the llm_station login's own defaults: read-only transactions and a
#      30-second limit per statement. PostgreSQL lets a login set these for
#      itself. They are defaults a session can switch off, not a guard: the
#      guard is that the login holds no right to write.
#   2. checks what each login can and cannot do, and prints one line per check;
#      for llm_station, that includes the hourly job's own start-up check.
#   3. checks, as the agent login and from the catalog alone, that the retired
#      logins "llm" and "llm_replay" are gone, or are members of no role and
#      hold no right in schemas agent, asof and public. That is step 3 of
#      revision 4e7b65011bee's go-live order: after its migration and the
#      Terraform apply, before those two logins are deleted. No password of
#      theirs is read.
#
# The one write it makes is a row in agent.forecast_runs that it deletes again
# in the same transaction. No password is printed or put on a command line:
# each travels through a pipe into the Python process that uses it.
#
# Needs: gcloud signed in with the gke-gcloud-auth-plugin, kubectl pointing at
# the cluster, jq, uv. Exit code 0 only if every check came out as expected.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"
PATH="$(gcloud info --format='value(installation.sdk_root)')/bin:$PATH"
export PATH

tf_output() {
  terraform -chdir=infra output "$@"
}
project="$(tf_output -raw project_id)"
cluster="$(tf_output -raw cluster_name)"
database="$(tf_output -raw database_name)"
secrets="$(tf_output -json login_password_secrets)"

context="$(kubectl config current-context)"
if [[ "$context" != *"_${cluster}" ]]; then
  echo "kubectl points at another cluster, not ${cluster}. Stopping." >&2
  exit 1
fi
pod="$(kubectl -n velib get pods -l app.kubernetes.io/name=collector \
  --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')"

port=15432
# The passwords go to whatever answers on this port, so it must be our own forward.
if (exec 3<>"/dev/tcp/127.0.0.1/${port}") 2>/dev/null; then
  echo "Port ${port} on this machine is already in use. Free it and run again." >&2
  exit 1
fi
forward_log="$(mktemp)"
kubectl -n velib port-forward "pod/${pod}" "${port}:5432" >"$forward_log" 2>&1 &
forward=$!
trap 'kill "$forward" 2>/dev/null || true; rm -f "$forward_log"' EXIT
for _ in $(seq 1 100); do
  if ! kill -0 "$forward" 2>/dev/null; then
    echo "The port-forward to ${pod} stopped:" >&2
    cat "$forward_log" >&2
    exit 1
  fi
  if grep -q "Forwarding from 127.0.0.1:${port}" "$forward_log"; then
    break
  fi
  sleep 0.2
done
if ! grep -q "Forwarding from 127.0.0.1:${port}" "$forward_log"; then
  echo "The port-forward to ${pod} did not start within 20 seconds." >&2
  exit 1
fi

# Two lines on the pipe: the agent's password, then the llm_station's.
{
  gcloud secrets versions access latest --project "$project" \
    --secret "$(jq -r .agent <<<"$secrets")"
  echo
  gcloud secrets versions access latest --project "$project" \
    --secret "$(jq -r .llm_station <<<"$secrets")"
  echo
} | uv run python scripts/logins/check_logins.py --port "$port" --database "$database"
