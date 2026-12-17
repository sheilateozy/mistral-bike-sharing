#!/usr/bin/env bash
# Put the `agent` database login's password into the Kubernetes Secret velib-db-agent.
#
#   scripts/logins/agent_db_secret.sh PROJECT SECRET_MANAGER_SECRET KUBE_CONTEXT
#
# scripts/release/forecast_hourly.sh runs it; the hourly forecast pod (and the agent job)
# read the password from that Secret, key `password`. The password comes from
# Secret Manager and goes to kubectl on stdin: it is never printed, put on a
# command line or written to a file.
#
# A Secret that already holds a password is kept. Nothing is created unless a
# non-empty password was read, and a Secret with an empty password is refused,
# not kept: an empty one would make every hourly pod fail to log in.
set -euo pipefail

if (($# != 3)); then
  sed -n '4p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi
project="$1"
manager_secret="$2"
context="$3"
name=velib-db-agent
key=password

kube() {
  kubectl --context "$context" -n velib "$@"
}

if [[ -n "$(kube get secret "$name" --ignore-not-found -o name)" ]]; then
  stored="$(kube get secret "$name" -o "jsonpath={.data.${key}}")"
  if [[ -z "$stored" ]]; then
    echo "The Secret ${name} exists but holds no password. Remove it, then run this again:" >&2
    echo "  kubectl -n velib delete secret ${name}" >&2
    exit 1
  fi
  echo "Kept the existing Secret ${name}. After a password change, delete it and run this again:"
  echo "  kubectl -n velib delete secret ${name}"
  exit 0
fi

# A failed read stops the script here (set -e), before anything is created.
password="$(gcloud secrets versions access latest --project "$project" --secret "$manager_secret")"
if [[ -z "$password" ]]; then
  echo "Secret Manager gave an empty password for ${manager_secret}; nothing was created." >&2
  exit 1
fi
# printf is built into bash, so the password is never in a process's arguments.
printf '%s' "$password" | kube create secret generic "$name" --from-file="${key}=/dev/stdin"
unset password
kube label secret "$name" app.kubernetes.io/part-of=velib-agent
