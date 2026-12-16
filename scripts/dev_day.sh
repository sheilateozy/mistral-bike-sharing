#!/usr/bin/env bash
# Run one past day of the agent on the cluster, as a labelled development run, by hand.
#
#   scripts/dev_day.sh forecasts 2026-12-08
#   scripts/dev_day.sh agent 2026-12-08 [FIRST_HOUR]
#
# It copies the pod of the live CronJob (forecast-hourly, then agent-job) as the
# cluster has it now, and changes only the command. So a development run has the live
# run's image, database, logins, keys, settings and machine. Nothing schedules it:
# each start is this command. The runs are saved as replays under dev-day-DAY, never
# as live ones, and the live agent's login can't read them.
#
# `forecasts` asks Timestral for the day's 24 hours and the 4 before it, which the
# first hours' unusual-trips check reads. Only one forecast machine fits the disk
# quota, so it starts between 15 and 25 past and is stopped at 3 past, before the next
# live forecast. Hours already saved are skipped: run it again to finish a day.
#
# `agent` runs the day's hours in order, writes the score rows, then judges each run.
# It spends API credit. It needs agent-job on the cluster but paused: the two don't fit
# next to the forecast. FIRST_HOUR (0 to 23, Paris) picks up a day that stopped part way.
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
  forecasts)
    if (($# > 2)); then usage; fi
    cronjob=forecast-hourly
    ;;
  agent) cronjob=agent-job ;;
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

live="$(kube get cronjob "$cronjob" -o json)"
# What differs from the live pod, as a jq filter over the Job's spec.
if [[ "$step" == forecasts ]]; then
  minute="$((10#$(date -u +%M)))"
  if ((minute < 15 || minute > 25)); then
    echo "Start it between 15 and 25 past the hour, after the live forecast; it's ${minute} past." >&2
    exit 1
  fi
  seconds="$(((63 - minute) * 60))"
  # shellcheck disable=SC2016 # $words is jq's variable
  change='.template.spec.containers[0].args += $words'
  words=(--replay "$label" --clock "$(clock -4)" --last-clock "$(clock 23)")
else
  if [[ "$(jq -r '.spec.suspend // false' <<<"$live")" != true ]]; then
    echo "Pause agent-job first: the live run and this one don't fit on the machine together." >&2
    exit 1
  fi
  seconds=14400
  # The live commands, one hour after another. A failed hour stops the day.
  # shellcheck disable=SC2016 # the pod's shell and jq fill these in
  run='label="$1"; shift
for clock in "$@"; do
  python -m velib.agent.job --replay "$label" --clock "$clock" || exit 1
done
python -m velib.agent.evals --write-scores --label "$label" && python -m velib.agent.evals --judge --label "$label"'
  # shellcheck disable=SC2016 # $words is jq's variable
  change='.template.spec.containers[0].command = $words'
  words=(sh -c "$run" dev-day "$label")
  for ((hour = first_hour; hour < 24; hour++)); do words+=("$(clock "$hour")"); done
fi

name="dev-${step}-${day}-$(date -u +%H%M%S)"
# One try: a second pod would pay for the same agent runs again. The machine isn't
# scaled away under it. Its own app name keeps it out of the live forecast's alerts.
jq --arg name "$name" --argjson seconds "$seconds" '{
  apiVersion: "batch/v1",
  kind: "Job",
  metadata: {name: $name, namespace: "velib", labels: {"app.kubernetes.io/name": "dev-day"}},
  spec: ($ARGS.positional as $words | .spec.jobTemplate.spec
    | del(.podFailurePolicy)
    | .backoffLimit = 0
    | .activeDeadlineSeconds = $seconds
    | .ttlSecondsAfterFinished = 604800
    | .template.metadata.labels = {"app.kubernetes.io/name": "dev-day"}
    | .template.metadata.annotations["cluster-autoscaler.kubernetes.io/safe-to-evict"] = "false"
    | '"$change"')
}' --args -- "${words[@]}" <<<"$live" | kube create -f -

cat <<EOF
Started ${name}. To follow it:
  kubectl -n velib logs -f job/${name}
To stop it (hours already saved stay):
  kubectl -n velib delete job ${name}
EOF
