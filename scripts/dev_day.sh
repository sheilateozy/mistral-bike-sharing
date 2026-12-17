#!/usr/bin/env bash
# Run one past day of the agent on the cluster, as a labelled development run, by hand.
#
#   scripts/dev_day.sh agent 2026-12-08 [FIRST_HOUR]
#   scripts/dev_day.sh forecasts 2026-12-08
#
# It copies the pod of the live CronJob (forecast-hourly, then agent-job) as the
# cluster has it now, and changes only the command. So a development run has the live
# run's image, database, logins, keys, settings and machine. Nothing schedules it:
# each start is this command. The runs are saved as replays under dev-day-DAY, never
# as live ones, and the live agent's login can't read them.
#
# `agent` first asks the live database which of the day's forecasts are missing. If any
# are, it runs `forecasts` for the day, which saves them there, and waits. Then it runs
# the day's hours in order, writes the score rows and judges each run. It spends API
# credit. It needs agent-job on the cluster but paused: the two don't fit next to the
# forecast. FIRST_HOUR (0 to 23, Paris) picks up a day that stopped part way.
#
# `forecasts` asks Timestral for those of the day's 24 hours, and the 4 before it, which
# the first hours' unusual-trips check reads, that have no saved forecast of any kind.
# Only one forecast machine fits the disk quota, so it starts between 15 and 25 past and
# is stopped at 3 past, before the next live forecast.
#
# The agent was changed using the days of 5 to 11 December only, so only those run:
# the take-home week, 12 to 18 December, stays unseen.
set -euo pipefail

usage() {
  sed -n '4,5p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

if (($# < 2 || $# > 3)); then usage; fi
step="$1"
day="$2"
first_hour="${3:-0}"
case "$step" in
  forecasts) if (($# > 2)); then usage; fi ;;
  agent) ;;
  *) usage ;;
esac
if [[ ! "$day" =~ ^2026-12-(0[5-9]|1[01])$ ]]; then
  echo "The day must be one of the development days, 2026-12-05 to 2026-12-11." >&2
  exit 2
fi
if [[ ! "$first_hour" =~ ^([0-9]|1[0-9]|2[0-3])$ ]]; then usage; fi
label="dev-day-${day}"

# The UTC clock of a Paris hour of the day: Paris is one hour ahead all December.
clock() {
  python3 -c '
import datetime, sys
start = datetime.datetime.fromisoformat(sys.argv[1] + "T00:00+01:00")
moment = start + datetime.timedelta(hours=int(sys.argv[2]))
print(moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"))' "$day" "$1"
}

PATH="$(gcloud info --format='value(installation.sdk_root)')/bin:${PATH}"
export PATH
context="$(kubectl config current-context)"
kube() {
  kubectl --context "$context" -n velib "$@"
}

# Start a Job from CronJob $1's pod as the cluster has it now, named dev-$2-DAY-TIME,
# stopped after $3 seconds. $4 is the jq filter that puts the remaining words into the
# pod. Sets $name.
start_job() {
  local cronjob="$1" seconds="$3" change="$4"
  name="dev-$2-${day}-$(date -u +%H%M%S)"
  shift 4
  # One try: a second pod would pay for the same agent runs again. Its own app name keeps
  # it out of the live forecast's alerts. It has no "safe-to-evict: false" annotation:
  # Autopilot gives such a pod a machine of its own, and the disk quota has room for one.
  kube get cronjob "$cronjob" -o json | jq --arg name "$name" --argjson seconds "$seconds" '{
    apiVersion: "batch/v1",
    kind: "Job",
    metadata: {name: $name, namespace: "velib", labels: {"app.kubernetes.io/name": "dev-day"}},
    spec: ($ARGS.positional as $words | .spec.jobTemplate.spec
      | del(.podFailurePolicy)
      | .backoffLimit = 0
      | .activeDeadlineSeconds = $seconds
      | .ttlSecondsAfterFinished = 604800
      | .template.metadata.labels = {"app.kubernetes.io/name": "dev-day"}
      | '"$change"')
  }' --args -- "$@" | kube create -f -
}

# Wait for Job $1 to end; fails if it failed, or if it isn't there.
finished() {
  local ended
  while true; do
    ended="$(kube get job "$1" \
      -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type}{" "}{end}')" || return 1
    case "$ended" in
      *Complete*) return 0 ;;
      *Failed*) return 1 ;;
    esac
    sleep 10
  done
}

minute() {
  echo "$((10#$(date -u +%M)))"
}

start_forecasts() {
  local now
  now="$(minute)"
  if ((now < 15 || now > 25)); then
    echo "Start it between 15 and 25 past the hour, after the live forecast; it's ${now} past." >&2
    exit 1
  fi
  # shellcheck disable=SC2016 # $words is jq's variable
  start_job forecast-hourly forecasts "$(((63 - now) * 60))" \
    '.template.spec.containers[0].args += $words' \
    --replay "$label" --clock "$(clock -4)" --last-clock "$(clock 23)"
}

# The day's hours with no saved forecast, one a line, from a Job in the agent's own pod.
missing_forecasts() {
  local found
  # Each step stops by hand: bash 3.2 has no errexit inside $(...).
  # shellcheck disable=SC2016 # $words is jq's variable
  start_job agent-job check 900 '.template.spec.containers[0].command = $words' \
    python -m velib.agent.timestral.saved --clock "$(clock -4)" --last-clock "$(clock 23)" >&2 \
    || return 1
  if ! finished "$name"; then
    echo "The check for saved forecasts failed: kubectl -n velib logs job/${name} -c agent" >&2
    return 1
  fi
  found="$(kube logs "job/${name}" -c agent)" || return 1
  # Only a whole answer counts: an empty log is not "nothing missing".
  if [[ "$found" != *"checked "*" hours"* ]]; then
    echo "The check for saved forecasts gave no answer." >&2
    return 1
  fi
  sed -n 's/^missing //p' <<<"$found"
}

if [[ "$step" == forecasts ]]; then
  start_forecasts
else
  if [[ "$(kube get cronjob agent-job -o json | jq -r '.spec.suspend // false')" != true ]]; then
    echo "Pause agent-job first: the live run and this one don't fit on the machine together." >&2
    exit 1
  fi
  missing="$(missing_forecasts)"
  if [[ -n "$missing" ]]; then
    echo "$(wc -l <<<"$missing" | tr -d ' ') hours have no saved forecast: forecasting them first."
    while (($(minute) < 15 || $(minute) > 25)); do sleep 30; done
    start_forecasts
    # A day that didn't finish in time keeps what it saved; the check below decides.
    finished "$name" || true
    missing="$(missing_forecasts)"
    if [[ -n "$missing" ]]; then
      echo "Still no forecast for: ${missing//$'\n'/ }. Run this again to finish them." >&2
      exit 1
    fi
  fi
  # The live commands, one hour after another. A failed hour stops the day.
  # shellcheck disable=SC2016 # the pod's shell fills these in
  run='label="$1"; shift
for clock in "$@"; do
  python -m velib.agent.job --replay "$label" --clock "$clock" || exit 1
done
python -m velib.agent.evals --write-scores --label "$label" && python -m velib.agent.evals --judge --label "$label"'
  hours=()
  for ((hour = first_hour; hour < 24; hour++)); do hours+=("$(clock "$hour")"); done
  # shellcheck disable=SC2016 # $words is jq's variable
  start_job agent-job agent 14400 '.template.spec.containers[0].command = $words' \
    sh -c "$run" dev-day "$label" "${hours[@]}"
fi

cat <<EOF
Started ${name}. To follow it:
  kubectl -n velib logs -f job/${name}
To stop it (hours already saved stay):
  kubectl -n velib delete job ${name}
EOF
