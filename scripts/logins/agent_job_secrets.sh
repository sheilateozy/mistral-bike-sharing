#!/usr/bin/env bash
# Make the agent job's two own Kubernetes Secrets, if they aren't there yet.
#
#   scripts/logins/agent_job_secrets.sh PROJECT KUBE_CONTEXT [ENV_FILE]
#
# - velib-db-llm-station, key `password`: the `llm_station` login's password, which
#   the agent's own SQL runs under. It is read from Secret Manager
#   (velib-db-llm_station-password, made by infra/logins.tf). Run this after the
#   Terraform apply that makes that login, and before the CronJob is applied.
# - agent-job-keys, keys MISTRAL_API_KEY, EXA_API_KEY and ANTHROPIC_API_KEY (the
#   judges' key): read from ENV_FILE (the repo's Git-ignored .env, lines KEY=value,
#   quotes and `export` allowed) when it is given. Without it, from stdin: the
#   Mistral key on the first line, the Exa key on the second and the Anthropic key
#   on the third. At a terminal the typing isn't shown. A Secret made before the
#   Anthropic key lacks it: it is refused, to be deleted and made again.
#
# The agent login's own Secret, velib-db-agent, is scripts/logins/agent_db_secret.sh's.
# No value is ever printed, put on a command line or written to a file: each goes
# to kubectl on a pipe. A Secret that already holds every key is kept. Nothing is
# made from an empty value, and a Secret holding an empty value is refused, not
# kept: the hourly pod would fail on it every hour.
set -euo pipefail

if (($# < 2 || $# > 3)); then
  sed -n '4p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi
project="$1"
context="$2"
env_file="${3:-}"
if [[ -n "$env_file" && ! -f "$env_file" ]]; then
  echo "${env_file} is not a file; nothing was made." >&2
  exit 1
fi
password_key=password

kube() {
  kubectl --context "$context" -n velib "$@"
}

# Whether Secret $1 is there with every key in $2... non-empty. Stops the script
# when it is there with one empty or missing: that needs a person to look.
already_there() {
  local name="$1"
  shift
  if [[ -z "$(kube get secret "$name" --ignore-not-found -o name)" ]]; then
    return 1
  fi
  local key stored
  for key in "$@"; do
    stored="$(kube get secret "$name" -o "jsonpath={.data.${key}}")"
    if [[ -z "$stored" ]]; then
      echo "The Secret ${name} exists but its ${key} is empty. Remove it, then run this again:" >&2
      echo "  kubectl -n velib delete secret ${name}" >&2
      exit 1
    fi
  done
  echo "Kept the existing Secret ${name}. To replace it, delete it and run this again:"
  echo "  kubectl -n velib delete secret ${name}"
  return 0
}

if ! already_there velib-db-llm-station "$password_key"; then
  # A failed read stops the script here (set -e), before anything is made.
  password="$(gcloud secrets versions access latest --project "$project" \
    --secret velib-db-llm_station-password)"
  if [[ -z "$password" ]]; then
    echo "Secret Manager gave an empty password for velib-db-llm_station-password;" \
      "nothing was made." >&2
    exit 1
  fi
  # printf is built into bash, so the password is never in a process's arguments.
  printf '%s' "$password" \
    | kube create secret generic velib-db-llm-station --from-file="${password_key}=/dev/stdin"
  unset password
  kube label secret velib-db-llm-station app.kubernetes.io/part-of=velib-agent
fi

if ! already_there agent-job-keys MISTRAL_API_KEY EXA_API_KEY ANTHROPIC_API_KEY; then
  mistral=""
  exa=""
  anthropic=""
  if [[ -n "$env_file" ]]; then
    # Read by bash itself, line by line: no value reaches another program's arguments.
    # A later line for the same key wins, as python-dotenv reads it.
    while IFS= read -r line || [[ -n "$line" ]]; do
      line="${line%$'\r'}"
      line="${line#export }"
      name="${line%%=*}"
      [[ "$line" == *=* ]] || continue
      value="${line#*=}"
      # As python-dotenv reads it: a quoted value ends at its closing quote; an
      # unquoted one ends at " #" (a comment), trailing spaces dropped.
      quote="${value:0:1}"
      if [[ "$quote" == '"' || "$quote" == "'" ]]; then
        rest="${value:1}"
        if [[ "$rest" == *"$quote"* ]]; then
          value="${rest%%"$quote"*}"
        fi
      else
        value="${value%% #*}"
        value="${value%"${value##*[![:space:]]}"}"
      fi
      case "$name" in
        MISTRAL_API_KEY) mistral="$value" ;;
        EXA_API_KEY) exa="$value" ;;
        ANTHROPIC_API_KEY) anthropic="$value" ;;
      esac
    done <"$env_file"
    unset line value rest
  else
    if [[ -t 0 ]]; then
      echo "Paste the Mistral API key, then Enter, then the Exa API key, then Enter," \
        "then the Anthropic API key, then Enter:" >&2
    fi
    IFS= read -rs mistral || true
    IFS= read -rs exa || true
    IFS= read -rs anthropic || true
    # A key pasted from a Windows file ends in a carriage return: not part of the key.
    mistral="${mistral%$'\r'}"
    exa="${exa%$'\r'}"
    anthropic="${anthropic%$'\r'}"
  fi
  if [[ -z "$mistral" || -z "$exa" || -z "$anthropic" ]]; then
    echo "An API key was empty or missing; agent-job-keys was not made." >&2
    exit 1
  fi
  # The keys go to kubectl on one pipe, as an env file; none is ever an argument.
  printf 'MISTRAL_API_KEY=%s\nEXA_API_KEY=%s\nANTHROPIC_API_KEY=%s\n' \
    "$mistral" "$exa" "$anthropic" \
    | kube create secret generic agent-job-keys --from-env-file=/dev/stdin
  unset mistral exa anthropic
  kube label secret agent-job-keys app.kubernetes.io/part-of=velib-agent
fi
