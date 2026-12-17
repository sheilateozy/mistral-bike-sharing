# Three emails for the live hourly agent job (deploy/agent-job/), sent to the same
# address as the other alerts. They are log-match alerts, like the forecast job's
# (forecast_alerts.tf says how those behave, what they cost and what they can't see).
#
#   the job gave up on an hour, couldn't save a station's
#   decision, or its score write failed                        -> alert 1 (its own log line)
#   every try crashed or ran out of time, or a start was missed -> alert 2 (Job or CronJob event)
#   the hour "finished", but a station's agent run failed, so
#   no move was saved for it                                    -> alert 3 (the hour's last log line)
#
# Alert 3 is the one that notices an API key out of credit: every run then fails at
# once, the hour still ends as finished, and alerts 1 and 2 stay quiet.
#
# What none of them sees: a CronJob left suspended, and a run that finished without
# web search because Exa refused it (the run's own trace shows that), and a judge
# that failed (`station_judges_failed`): the run it judges is safe.
# Development runs carry another pod label and Job name, so they send nothing.

locals {
  agent_logs = join(" AND ", [
    "resource.type=\"k8s_container\"",
    "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
    "resource.labels.namespace_name=\"velib\"",
    "resource.labels.container_name=\"agent\"",
    "labels.\"k8s-pod/app_kubernetes_io/name\"=\"agent-job\"",
  ])

  # Log lines of src/velib/agent/job/run_hour.py and job_then_scores.py.
  # tests/release/test_agent_alerts.py checks the code still logs each one.
  agent_failure_events = [
    "agent_hour_missed",
    "agent_hours_never_ran",
    "station_not_saved",
    "eval_scores_failed",
    "eval_scores_timed_out",
  ]

  # The ten stations the job runs on; the same test holds them to the job's own list.
  # The hour's last line has one entry per station run, station id => "agent" or
  # "failed", and a log filter can't look inside it without naming the station.
  agent_stations = [
    1056715831,
    66491367,
    100798076,
    20431005501,
    284711589,
    129103849,
    66491407,
    129025451,
    576188379,
    66491379,
  ]
  agent_failed = join(" OR ", [
    for station in local.agent_stations : "jsonPayload.runs.\"${station}\"=\"failed\""
  ])
}

# Alert 1: the job logged that an hour was missed, that a station's decision wasn't
# saved, or that the score write failed.
resource "google_monitoring_alert_policy" "agent_hour_missed" {
  display_name = "Velib: hourly agent missed an hour or couldn't save its results"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "The agent job logged a missed hour or a failed save"

    condition_matched_log {
      filter = "${local.agent_logs} AND jsonPayload.event=(\"${join("\" OR \"", local.agent_failure_events)}\")"

      label_extractors = {
        event = "EXTRACT(jsonPayload.event)"
        job   = "EXTRACT(labels.\"k8s-pod/job-name\")"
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
    subject   = "Velib agent: $${log.extracted_label.event} in $${log.extracted_label.job}"
    mime_type = "text/markdown"
    content   = <<-EOT
      The hourly agent job `$${log.extracted_label.job}` logged `$${log.extracted_label.event}`.

      - `agent_hour_missed`: no live forecast for the hour arrived by 25 past, so no agent ran. The hour is never filled in later. Check the forecast job first.
      - `agent_hours_never_ran`: earlier live hours have no agent run at all; the line gives the first and last. They are saved as missed.
      - `station_not_saved`: one station has no saved decision for the hour; the others are safe. The line names the station. It can't be run later.
      - `eval_scores_failed`, `eval_scores_timed_out`: the hour itself is safe. The next hour writes its scores too. Look into it if this comes twice in a row.

      What the pod logged: `kubectl -n velib logs job/$${log.extracted_label.job} -c agent --tail 50`
    EOT
  }
}

# Alert 2: Kubernetes reported a problem with an agent Job, the final score write's
# Job, or either CronJob. Same events as the forecast's alert 2, but for UnexpectedJob:
# Kubernetes logs that Warning when a person starts a Job by hand from the CronJob
# (`kubectl create job --from=cronjob/...`), and nothing has failed.
resource "google_monitoring_alert_policy" "agent_job_failed" {
  display_name = "Velib: hourly agent job failed or didn't start"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "A Warning event for an agent-job or agent-final-scores Job or CronJob"

    condition_matched_log {
      filter = join(" AND ", [
        "logName=\"projects/${var.project_id}/logs/events\"",
        "resource.type=\"k8s_cluster\"",
        "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
        "jsonPayload.involvedObject.namespace=\"velib\"",
        "jsonPayload.involvedObject.name=~\"^agent-(job|final-scores)(-[0-9]+)?$\"",
        "jsonPayload.type=\"Warning\"",
        "NOT jsonPayload.reason=\"UnexpectedJob\"",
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
    subject   = "Velib agent: $${log.extracted_label.reason} on $${log.extracted_label.object}"
    mime_type = "text/markdown"
    content   = <<-EOT
      Kubernetes reported `$${log.extracted_label.reason}` for `$${log.extracted_label.object}`. For `agent-job`, the live hour can't be run later.

      For `agent-final-scores` (once, at 01:25 Paris on 19 December) nothing is lost: it only writes scores and judges runs already saved, so it can be started again by hand.

      - `BackoffLimitExceeded`: the first try and both retries failed.
      - `DeadlineExceeded`: the Job ran into its time limit, or its pod never got a machine.
      - Any CronJob event (such as a missed start): the hour's Job may not have run at all.

      Check, in order:
      1. `kubectl -n velib describe job $${log.extracted_label.object}` (or `describe cronjob agent-job`)
      2. `kubectl -n velib logs -l app.kubernetes.io/name=agent-job -c agent --tail 50` (for the final scores: `name=agent-final-scores -c scores`)
    EOT
  }
}

# Alert 3: the hour finished, but at least one station's agent run failed, so no move
# was saved for it. One email an hour at most: the line is logged once, at the end.
resource "google_monitoring_alert_policy" "agent_fell_back" {
  display_name = "Velib: an agent run failed and no move was saved for its station"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "The hour's last line has a station marked failed"

    condition_matched_log {
      filter = "${local.agent_logs} AND jsonPayload.event=\"agent_hour_finished\" AND (${local.agent_failed})"

      label_extractors = {
        clock = "EXTRACT(jsonPayload.clock)"
        job   = "EXTRACT(labels.\"k8s-pod/job-name\")"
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
    subject   = "Velib agent: a failed run in the hour of $${log.extracted_label.clock}"
    mime_type = "text/markdown"
    content   = <<-EOT
      In the hour of `$${log.extracted_label.clock}` (UTC), at least one station's agent run failed or was stopped at 35 past, so no move was saved for it: no bikes move there this hour.

      - Every station in the line says `failed`: most likely the Mistral key is out of credit or refused. Check the balance first: every hour goes the same way until it is fixed.
      - One station: a single run failed. `agent.agent_runs` says why in its error.

      The line: `kubectl -n velib logs job/$${log.extracted_label.job} -c agent | grep agent_hour_finished`
    EOT
  }
}
