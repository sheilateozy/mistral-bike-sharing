#!/usr/bin/env bash
# A read-only health check of the live collector. It changes nothing.
#
#   scripts/check_collector.sh
#
# Prints: the collector copies and their zones, what the last 24 hours of the
# fetch log say (missed minutes, failed fetches), how fresh the saved rows are
# and what values they hold, the alerts and any open incident, and what the raw
# bucket holds and when its newest file was saved.
#
# Needs: the cloud setup applied, gcloud signed in with the
# gke-gcloud-auth-plugin installed, kubectl, jq and curl.
#
# The project's name is replaced with <project> in everything printed, error
# messages included, so the output is safe to paste elsewhere.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

output() {
  terraform -chdir=infra output -raw "$1"
}

project_id="$(output project_id)"
region="$(output region)"
cluster="$(output cluster_name)"
bucket="$(output raw_bucket)"

scrub() {
  sed -u "s/${project_id}/<project>/g"
}
# Error messages can name the project too (a failed database login names its
# user, for one), so they go through the same filter.
exec 2> >(scrub >&2)

# One GET on a Google API. A refused call ends the check and prints Google's
# own message as an error, so it can never read as "nothing found".
google_get() {
  local body
  if ! body="$(curl -sS --fail-with-body -H "Authorization: Bearer ${token}" "$1")"; then
    printf '%s\n' "$body" >&2
    return 1
  fi
  printf '%s\n' "$body"
}

# kubectl logs in through Google's plugin, which gcloud installs next to itself
# and not always on the PATH.
PATH="$(gcloud info --format='value(installation.sdk_root)')/bin:${PATH}"
export PATH
# A kubeconfig of its own, so this check never changes which cluster the
# user's own kubectl points at.
KUBECONFIG="$(mktemp)"
export KUBECONFIG
trap 'rm -f "$KUBECONFIG"' EXIT
if ! connect_output="$(gcloud container clusters get-credentials "$cluster" \
  --location "$region" --project "$project_id" --dns-endpoint 2>&1)"; then
  echo "Couldn't connect to the cluster:" >&2
  echo "$connect_output" >&2
  exit 1
fi

echo "=== Collector check at $(date -u +%Y-%m-%dT%H:%M:%SZ)"

echo
echo "--- Collector copies (expect 2, Running, ready, in different zones)"
kubectl -n velib get pods -l app.kubernetes.io/name=collector \
  -o 'custom-columns=POD:.metadata.name,NODE:.spec.nodeName,PHASE:.status.phase,READY:.status.containerStatuses[0].ready,RESTARTS:.status.containerStatuses[0].restartCount,STARTED:.status.startTime' \
  | scrub
kubectl get nodes -L topology.kubernetes.io/zone --no-headers \
  -o 'custom-columns=NODE:.metadata.name,ZONE:.metadata.labels.topology\.kubernetes\.io/zone' | scrub

echo
echo "--- Warnings and errors the copies logged in the last 24 hours (event and count)"
pods="$(kubectl -n velib get pods -l app.kubernetes.io/name=collector -o name)"
for pod in $pods; do
  echo "${pod}:"
  # A copy that hasn't started has no logs to read: say so and carry on.
  if ! lines="$(kubectl -n velib logs "$pod" -c collector --since=24h)"; then
    echo "  (couldn't read this copy's logs)"
    continue
  fi
  # Blank lines are skipped. A line that isn't a JSON object (a raw Python
  # traceback) is counted, not dropped. No lines at all prints nothing.
  printf '%s' "$lines" \
    | jq -R -r 'select(length > 0)
        | ((fromjson? | objects) // {severity: "?", event: "(a line that is not JSON)"})
        | select(.severity != "INFO") | .event // "(no event name)"' | sort | uniq -c
done

echo
echo "--- Database (asked through one collector copy)"
pod="$(kubectl -n velib get pods -l app.kubernetes.io/name=collector \
  --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}')"
pod="${pod%% *}"
if [[ -z "$pod" ]]; then
  echo "NO COLLECTOR COPY IS RUNNING, so the database can't be asked from here."
else
  kubectl -n velib exec -i "$pod" -c collector -- python - <<'PY' | scrub
"""Print what the tables say about the last 24 hours. Reads only."""

import os

import sqlalchemy

QUESTIONS = {
    # A minute is missed only when NO copy logged a successful fetch for it.
    "station feed, last 24 h: minutes expected / missed by every copy": """
        with span as (
          select greatest(now() - interval '24 hours', min(scheduled_at)) as first_minute
          from fetch_log where feed = 'station_status'
        ),
        minutes as (
          select generate_series(
            date_trunc('minute', (select first_minute from span)),
            date_trunc('minute', now() - interval '2 minutes'),
            interval '1 minute') as minute
        ),
        fetched as (
          select distinct scheduled_at as minute
          from fetch_log where feed = 'station_status' and ok
        )
        select count(*) || ' / ' || count(*) filter (where fetched.minute is null)
        from minutes left join fetched using (minute)
    """,
    "the missed minutes (first 20)": """
        with span as (
          select greatest(now() - interval '24 hours', min(scheduled_at)) as first_minute
          from fetch_log where feed = 'station_status'
        ),
        minutes as (
          select generate_series(
            date_trunc('minute', (select first_minute from span)),
            date_trunc('minute', now() - interval '2 minutes'),
            interval '1 minute') as minute
        ),
        fetched as (
          select distinct scheduled_at as minute
          from fetch_log where feed = 'station_status' and ok
        )
        select coalesce(string_agg(to_char(minute at time zone 'UTC', 'MM-DD HH24:MI'), ', '), 'none')
        from (
          select minute from minutes left join fetched using (minute)
          where fetched.minute is null order by minute limit 20
        ) missed
    """,
    "fetch attempts, last 24 h (feed, copy, ok = count)": """
        select coalesce(string_agg(line, '; '), 'none') from (
          select feed || ' ' || right(collector, 5) || ' ' || ok || ' = ' || count(*) as line
          from fetch_log where scheduled_at > now() - interval '24 hours'
          group by feed, collector, ok order by feed, collector, ok
        ) lines
    """,
    "latest failed fetches (first 5)": """
        select coalesce(string_agg(line, ' | '), 'none') from (
          select to_char(scheduled_at at time zone 'UTC', 'MM-DD HH24:MI') || ' ' || feed
                 || ': ' || left(coalesce(error, ''), 80) as line
          from fetch_log where not ok and scheduled_at > now() - interval '24 hours'
          order by scheduled_at desc limit 5
        ) lines
    """,
    "stations": "select count(*) from stations",
    "15-minute rows: marks / rows / newest mark / minutes since it": """
        select count(distinct ts) || ' / ' || count(*) || ' / '
               || coalesce(to_char(max(ts) at time zone 'UTC', 'MM-DD HH24:MI'), 'none') || ' / '
               || coalesce(round(extract(epoch from now() - max(ts)) / 60)::text, '-')
        from station_status_15min
    """,
    "15-minute marks missing in the last 24 h, since the collector's first fetch": """
        with span as (
          -- Both ends sit on a quarter hour: the first mark inside the last 24
          -- hours, and the last mark the tidy job has surely had time to build.
          -- The table also holds history loaded from elsewhere, with gaps of its
          -- own, so the count starts at the first mark the collector could build:
          -- the one after its first fetch in fetch_log, not the table's oldest row.
          select greatest(
                   date_bin('15 minutes', now() - interval '24 hours', timestamptz 'epoch')
                     + interval '15 minutes',
                   date_bin('15 minutes', min(scheduled_at), timestamptz 'epoch')
                     + interval '15 minutes') as first_mark,
                 date_bin('15 minutes', now(), timestamptz 'epoch') - interval '15 minutes'
                   as last_mark
          from fetch_log
          where feed = 'station_status'
        ),
        marks as (
          select generate_series(
            (select first_mark from span), (select last_mark from span), interval '15 minutes'
          ) as ts
        )
        select count(*) from marks
        where exists (select 1 from station_status_15min)
          and not exists (select 1 from station_status_15min rows where rows.ts = marks.ts)
    """,
    "weather: forecast rows / newest fetch / minutes since it": """
        select count(*) || ' / '
               || coalesce(to_char(max(fetched_at) at time zone 'UTC', 'MM-DD HH24:MI'), 'none') || ' / '
               || coalesce(round(extract(epoch from now() - max(fetched_at)) / 60)::text, '-')
        from weather_forecasts
    """,
    # The questions below look at the saved values themselves, not only at how
    # many rows there are: a table can keep growing while its rows are empty.
    "newest mark: rows / rows with bike counts / readings per row, fewest-average-most": """
        select count(*) || ' / ' || count(bikes) || ' / '
               || coalesce(min(readings_got) || '-' || round(avg(readings_got), 1) || '-'
                           || max(readings_got), '-')
        from station_status_15min
        where ts = (select max(ts) from station_status_15min)
    """,
    "newest mark, all stations together: bikes / free docks / stations with 0 bikes": """
        select coalesce(sum(bikes)::text, '-') || ' / ' || coalesce(sum(docks)::text, '-') || ' / '
               || count(*) filter (where bikes = 0)
        from station_status_15min
        where ts = (select max(ts) from station_status_15min)
    """,
    "marks in the last 24 h: how many / fewest rows in one / most rows in one": """
        select count(*) || ' / ' || coalesce(min(row_count)::text, '-') || ' / '
               || coalesce(max(row_count)::text, '-')
        from (
          select count(*) as row_count from station_status_15min
          where ts > now() - interval '24 hours' group by ts
        ) marks
    """,
    "weather fetches in the last 24 h: how many / fewest rows in one / most rows in one": """
        select count(*) || ' / ' || coalesce(min(row_count)::text, '-') || ' / '
               || coalesce(max(row_count)::text, '-')
        from (
          select count(*) as row_count from weather_forecasts
          where fetched_at > now() - interval '24 hours' group by fetched_at
        ) fetches
    """,
    "newest weather fetch: rows / rows with a temperature / rows with a wind speed": """
        select count(*) || ' / ' || count(temperature_c) || ' / ' || count(wind_speed_kmh)
        from weather_forecasts
        where fetched_at = (select max(fetched_at) from weather_forecasts)
    """,
    "newest forecast for central Paris, step nearest to now: time / temperature C / wind km/h": """
        select coalesce((
          select to_char(target_time at time zone 'UTC', 'MM-DD HH24:MI') || ' / '
                 || coalesce(temperature_c::text, 'empty') || ' / '
                 || coalesce(wind_speed_kmh::text, 'empty')
          from weather_forecasts
          where fetched_at = (select max(fetched_at) from weather_forecasts) and point = 4
          order by abs(extract(epoch from target_time - now()))
          limit 1
        ), 'none')
    """,
    "weather model runs: rows / newest fetch / models at that fetch / minutes since the newest run was published": """
        select count(*) || ' / '
               || coalesce(to_char(max(fetched_at) at time zone 'UTC', 'MM-DD HH24:MI'), 'none') || ' / '
               || count(*) filter (where fetched_at = (select max(fetched_at) from weather_model_runs))
               || ' / '
               || coalesce(round(extract(epoch from now() - max(run_published_at)) / 60)::text, '-')
        from weather_model_runs
    """,
    "database size": "select pg_size_pretty(pg_database_size(current_database()))",
}

engine = sqlalchemy.create_engine(os.environ["DATABASE_URL"])
with engine.connect() as connection:
    for name, sql in QUESTIONS.items():
        print(f"{name}: {connection.execute(sqlalchemy.text(sql)).scalar()}")
PY
fi

echo
echo "--- Alerts (expect 3, enabled) and incidents (expect none open)"
token="$(gcloud auth print-access-token)"
google_get "https://monitoring.googleapis.com/v3/projects/${project_id}/alertPolicies" \
  | jq -r '.alertPolicies // [] | .[] | "\(if .enabled then "enabled " else "DISABLED" end)  \(.displayName)"'
# Only the newest page of incidents is read: plenty for a twice-daily look.
google_get "https://monitoring.googleapis.com/v3/projects/${project_id}/alerts" \
  | jq -r '(.alerts // []) as $all
      | "incidents on record: \($all | length), open now: \($all | map(select(.state == "OPEN")) | length)",
        ($all | sort_by(.openTime) | reverse | .[0:5][]
          | "  \(.state)  opened \(.openTime)  closed \(.closeTime // "-")  \(.policy.displayName // "")")'

echo
echo "--- Raw bucket (files, bytes and the newest file's save time per folder; it is $(date -u +%Y-%m-%dT%H:%M:%SZ) now)"
if listing="$(gcloud storage ls --long --recursive "gs://${bucket}/**" 2>&1)"; then
  awk -v prefix="gs://${bucket}/" '
    index($3, prefix) == 1 {
      split(substr($3, length(prefix) + 1), part, "/")
      folder = part[1] "/" part[2]
      files[folder] += 1
      bytes[folder] += $1
      # Times are written like 2026-12-12T10:33:51Z, so the latest one sorts last as text.
      if ($2 > newest[folder]) newest[folder] = $2
    }
    END {
      for (folder in files) {
        printf "%-28s %7d files %9.1f MB   newest %s\n", folder, files[folder], bytes[folder] / 1048576, newest[folder]
      }
    }' <<<"$listing" | sort
elif [[ "$listing" == *"matched no objects"* ]]; then
  echo "(the bucket is empty)"
else
  echo "Couldn't list the bucket:" >&2
  echo "$listing" >&2
  exit 1
fi

echo
echo "--- What is running that costs money"
gcloud sql instances list --project "$project_id" \
  --format='table[no-heading](name,settings.tier,settings.availabilityType,state)' | scrub
kubectl get pods -A --field-selector=status.phase=Running --no-headers \
  -o 'custom-columns=NS:.metadata.namespace' | grep -v -E '^(kube-system|gke-|gmp-)' | sort | uniq -c \
  | sed 's/^/pods running in namespace: /'
