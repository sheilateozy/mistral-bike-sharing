# Two emails for the live hourly forecast (deploy/forecast-hourly/), sent to the
# same address as the collector's alerts (alerts.tf).
#
# Both are log-match alerts: Google checks every new log entry against the
# filter and emails when one matches. There is no log-based metric and no
# counting window, so they don't wait for the 10-minute ingestion delay that the
# collector's absence alerts must allow for. Together they cover every way an
# hour ends without a saved forecast:
#
#   the job gave up, or forecast only some stations   -> alert 1 (its own log line)
#   every try crashed, or a try was still going when its 28-minute limit ran out (36 to 41 past),
#   or its pod never got a machine                    -> alert 2 (Job event)
#   the CronJob missed a start                         -> alert 2 (CronJob event)
#
# What neither sees: a CronJob that was suspended or deleted (on purpose or by a
# bad deploy), and the rare Kubernetes event GKE fails to export. A capacity
# problem shows up only later, as DeadlineExceeded.
#
# Cost: nothing now. Google charges for alerting from 1 September 2027 at the
# earliest, and then only for metric references and points returned; log-match
# conditions have neither (https://cloud.google.com/stackdriver/pricing,
# "Pricing for alerting"). The few log lines a day are inside the free Logging
# allowance.
#
# A log-match policy may hold only one condition, and Google requires a
# notification rate limit on it. Each distinct value of the extracted labels is
# its own rule, so two missed hours send two emails even within the limit.

locals {
  forecast_logs = join(" AND ", [
    "resource.type=\"k8s_container\"",
    "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
    "resource.labels.namespace_name=\"velib\"",
    "resource.labels.container_name=\"forecast\"",
    "labels.\"k8s-pod/app_kubernetes_io/name\"=\"forecast-hourly\"",
  ])
}

# Alert 1: the job logged that an hour was missed, or that it forecast only some
# of the ten stations because the others' hour hadn't come by 20 past.
resource "google_monitoring_alert_policy" "forecast_hour_missed" {
  display_name = "Velib: hourly forecast missed an hour or left stations out"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "The forecast job logged hour_missed or stations_without_their_hour"

    condition_matched_log {
      filter = "${local.forecast_logs} AND jsonPayload.event=(\"hour_missed\" OR \"stations_without_their_hour\")"

      label_extractors = {
        event = "EXTRACT(jsonPayload.event)"
        # The Job's name ends in its scheduled time; not every line has a clock field.
        job = "EXTRACT(labels.\"k8s-pod/job-name\")"
      }
    }
  }

  alert_strategy {
    notification_rate_limit {
      period = "300s"
    }
    # The shortest Google allows for a log-match alert.
    auto_close = "1800s"
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    subject   = "Velib forecast: $${log.extracted_label.event} in $${log.extracted_label.job}"
    mime_type = "text/markdown"
    content   = <<-EOT
      The hourly forecast job `$${log.extracted_label.job}` logged `$${log.extracted_label.event}`. Its clock is the whole UTC hour just before the Job started; the pod's log line says it.

      - `hour_missed`: no forecast was saved for that hour. The run row in `agent.forecast_runs` says why in `settings.missed`: `no_hourly_rows` (none of the ten stations had its hour by 20 past) or `timeout` (the forecast was still running at 35 past). The hour is never filled in later.
      - `stations_without_their_hour`: the hour was forecast, but only for the stations whose hour had come by 20 past; `settings.missing_stations` lists the others.

      Check, in order:
      1. Did the collector build that hour? The collector's "no new hourly rows" alert, and `kubectl -n velib logs deploy/collector -c collector --since=2h | grep hours_built`.
      2. What did the forecast pod log? `kubectl -n velib logs -l app.kubernetes.io/name=forecast-hourly -c forecast --tail 50`
    EOT
  }
}

# Alert 2: Kubernetes reported a problem with a forecast Job or the CronJob: every
# try failed (BackoffLimitExceeded), a try was still going when its 28-minute limit ran out (36 to 41 past)
# (DeadlineExceeded, which is also what a pod stuck without a machine ends in),
# or the CronJob missed a start. These are Warning events, which GKE writes to
# the "events" log with resource type k8s_cluster. Events about the pods
# themselves are k8s_pod and are left out: a single pod's failure is retried.
resource "google_monitoring_alert_policy" "forecast_job_failed" {
  display_name = "Velib: hourly forecast job failed or didn't start"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "A Warning event for a forecast-hourly Job or the CronJob"

    condition_matched_log {
      filter = join(" AND ", [
        "logName=\"projects/${var.project_id}/logs/events\"",
        "resource.type=\"k8s_cluster\"",
        "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
        "jsonPayload.involvedObject.namespace=\"velib\"",
        "jsonPayload.involvedObject.name=~\"^forecast-hourly(-[0-9]+)?$\"",
        "jsonPayload.type=\"Warning\"",
      ])

      label_extractors = {
        reason = "EXTRACT(jsonPayload.reason)"
        object = "EXTRACT(jsonPayload.involvedObject.name)"
      }
    }
  }

  alert_strategy {
    notification_rate_limit {
      period = "300s"
    }
    auto_close = "1800s"
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    subject   = "Velib forecast: $${log.extracted_label.reason} on $${log.extracted_label.object}"
    mime_type = "text/markdown"
    content   = <<-EOT
      Kubernetes reported `$${log.extracted_label.reason}` for `$${log.extracted_label.object}`. That hour has no saved forecast unless an earlier try saved it, and it is never filled in later.

      - `BackoffLimitExceeded`: the first try and both retries failed.
      - `DeadlineExceeded`: a try was still going when its 28-minute limit ran out (36 to 41 past), or its pod never got a machine.
      - Any CronJob event (such as a missed start): the hour's Job may not have run at all.

      Check, in order:
      1. `kubectl -n velib get jobs,pods -l app.kubernetes.io/name=forecast-hourly`
      2. `kubectl -n velib describe job $${log.extracted_label.object}` (or `describe cronjob forecast-hourly`)
      3. `kubectl -n velib logs -l app.kubernetes.io/name=forecast-hourly -c forecast --tail 50`
    EOT
  }
}
