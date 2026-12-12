# The alert: an email when no fetch of the station feed has succeeded for 5 minutes.
# It watches the result we care about, not whether a container is running: a
# collector that is up but failing every fetch still sets it off.

# Step 1: count the collector's "fetch succeeded" log lines. Each collector copy
# writes one line of JSON per fetch; Google's log service parses the fields.
resource "google_logging_metric" "station_fetch_succeeded" {
  name        = "velib_station_fetch_succeeded"
  description = "Successful fetches of the Vélib' station status feed, counted from the collector's logs."

  filter = join(" AND ", [
    "resource.type=\"k8s_container\"",
    "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
    "resource.labels.namespace_name=\"velib\"",
    "jsonPayload.event=\"fetch_succeeded\"",
    "jsonPayload.feed=\"station_status\"",
  ])

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }

  depends_on = [google_project_service.enabled]
}

# Step 2: where the alert goes.
resource "google_monitoring_notification_channel" "email" {
  display_name = "Velib alerts by email"
  type         = "email"

  labels = {
    email_address = var.alert_email
  }

  depends_on = [google_project_service.enabled]
}

# Step 3: the rule. The counts of all collector copies are added up, so the alert
# fires only when no copy at all has succeeded for 5 minutes. It closes by itself
# as soon as a fetch succeeds again.
#
# Two limits to know. Google only starts watching once the first "fetch succeeded"
# line has arrived after this rule was created or changed, so a collector that has
# never succeeded can't set it off. And Google's count of log lines can lag by a few
# minutes; its docs suggest a 10-minute window for that reason. We keep 5 minutes,
# because every missed minute is data lost for good, and accept a rare false alarm.
resource "google_monitoring_alert_policy" "no_station_fetch" {
  display_name = "Velib: no successful station fetch for 5 minutes"
  combiner     = "OR"
  severity     = "CRITICAL"

  conditions {
    display_name = "No \"fetch succeeded\" log line for 5 minutes"

    condition_absent {
      filter   = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.station_fetch_succeeded.name}\" AND resource.type=\"k8s_container\""
      duration = "300s"

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
      }

      trigger {
        count = 1
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    subject   = "Velib collector: no successful station fetch for 5 minutes"
    mime_type = "text/markdown"
    content   = <<-EOT
      No collector copy has logged `fetch_succeeded` for the station status feed in the last 5 minutes.
      Every minute without a fetch is data lost for good.

      Check, in order:
      1. Are the collector pods running? `kubectl -n velib get pods`
      2. What do they log? `kubectl -n velib logs deploy/collector -c collector --since=10m`
      3. Is the Vélib' feed itself down? Open the station_status.json URL in a browser.
    EOT
  }
}
