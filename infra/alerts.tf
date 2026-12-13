# Alert 1: an email when no fetch of the station feed has succeeded for about 12 minutes.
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
# fires only when no copy at all has succeeded. It closes by itself as soon as a
# fetch succeeds again.
#
# Why about 12 minutes and not 5: Google's count of log lines can arrive up to 10
# minutes late (its page on alerts for log-based metrics: "the ingestion delay,
# which can be as large as 10 minutes"), and its metric-absence page says "If you
# monitor a log-based metric, then set the Rolling window field to at least 10
# minutes". A shorter window can raise a false alarm
# while fetches are fine. So the rule looks at the last 10 minutes
# (alignment_period) and fires when that window has stayed empty for 2 more
# minutes (duration).
#
# Measured in a fire drill on 12 Dec 2026: the email came 18 minutes after the
# last counted fetch, not 12. Google writes one last zero point and then takes a
# few minutes more. The alert closed by itself 4 minutes after fetches were
# counted again.
#
# One more limit: Google only starts watching once the first "fetch succeeded"
# line has arrived after this rule was created or changed, so a collector that
# has never succeeded can't set it off.
resource "google_monitoring_alert_policy" "no_station_fetch" {
  display_name = "Velib: no successful station fetch for over 10 minutes"
  combiner     = "OR"
  severity     = "CRITICAL"

  conditions {
    display_name = "No \"fetch succeeded\" log line for over 10 minutes"

    condition_absent {
      filter   = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.station_fetch_succeeded.name}\" AND resource.type=\"k8s_container\""
      duration = "120s"

      aggregations {
        alignment_period     = "600s"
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
    subject   = "Velib collector: no successful station fetch for over 10 minutes"
    mime_type = "text/markdown"
    content   = <<-EOT
      No collector copy has logged `fetch_succeeded` for the station status feed for over 10 minutes.
      Every minute without a fetch is data lost for good.

      Check, in order:
      1. Are the collector pods running? `kubectl -n velib get pods`
      2. What do they log? `kubectl -n velib logs deploy/collector -c collector --since=10m`
      3. Is the Vélib' feed itself down? Open the station_status.json URL in a browser.
    EOT
  }
}

# Two slower alerts for what the first one can't see: fetches that succeed while
# nothing reaches the database. Raw files are kept, so no data is lost in either
# case (rows are rebuilt from the files once the cause is fixed), which is why
# these wait longer before they email.
#
# Both follow Google's sizing rule for a count of log lines that arrive on a
# timer: the window must hold the 10-minute ingestion delay plus two of the
# expected lines.
#
# Measured in a fire drill on 12 Dec 2026: the "no 15-minute rows" email came 50
# minutes after the last counted line. The "no weather forecast" email
# came 3 hours 5 minutes after the last counted line.

# Alert 2: no 15-minute rows were saved. Each collector copy logs "mark_built"
# with the number of rows it saved, every 15 minutes. This catches a database or
# bucket that the tidy job can't reach. It doesn't catch a tidy job stuck on one
# later mark while it still rewrites the newest saved one; check the newest
# mark's age in the database for that.
resource "google_logging_metric" "status_rows_saved" {
  name        = "velib_status_rows_saved"
  description = "Runs of the tidy job that saved 15-minute station rows, counted from the collector's logs."

  filter = join(" AND ", [
    "resource.type=\"k8s_container\"",
    "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
    "resource.labels.namespace_name=\"velib\"",
    "jsonPayload.event=\"mark_built\"",
    "jsonPayload.rows>0",
  ])

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }

  depends_on = [google_project_service.enabled]
}

# Window: 10 minutes of delay + two 15-minute runs = 40 minutes, then 5 more empty.
resource "google_monitoring_alert_policy" "no_status_rows" {
  display_name = "Velib: no 15-minute rows saved for 45 minutes"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "No \"mark built\" log line with rows for 45 minutes"

    condition_absent {
      filter   = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.status_rows_saved.name}\" AND resource.type=\"k8s_container\""
      duration = "300s"

      aggregations {
        alignment_period     = "2400s"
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
    subject   = "Velib collector: no 15-minute rows saved for 45 minutes"
    mime_type = "text/markdown"
    content   = <<-EOT
      No collector copy has saved 15-minute station rows for 45 minutes.
      If raw files are still arriving in the bucket, nothing is lost: the rows are rebuilt from them once this is fixed.

      Check, in order:
      1. What does the tidy job log? `kubectl -n velib logs deploy/collector -c collector --since=1h | grep -E 'tidy|mark_built|job_'`
      2. Is the database up? Look at the Cloud SQL instance, and at the proxy: `kubectl -n velib logs deploy/collector -c cloud-sql-proxy --since=1h`
      3. Are raw files arriving? List the newest files under `velib/station_status/` in the bucket.
    EOT
  }
}

# Alert 4: no 15-minute flow rows were saved. Each collector copy logs
# "flows_built" with the number of rows it saved, every 15 minutes (7 minutes
# after each quarter hour). The flows job is separate from the tidy job, so it
# can stop while alert 2 stays quiet; this alert is what notices that. A run
# that fails on a mark logs nothing for it, and a mark with no rows logs rows=0,
# so a job stuck on one mark sets this off too. Unlike alert 2, it also fires
# when the station feed itself has been down for 45 minutes: with no new
# readings there are no flow rows to save.
#
# Measured in a fire drill on 13 Dec 2026: the email came 50 minutes after the
# last counted line, the same as alert 2.
resource "google_logging_metric" "flow_rows_saved" {
  name        = "velib_flow_rows_saved"
  description = "Runs of the flows job that saved 15-minute flow rows, counted from the collector's logs."

  filter = join(" AND ", [
    "resource.type=\"k8s_container\"",
    "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
    "resource.labels.namespace_name=\"velib\"",
    "jsonPayload.event=\"flows_built\"",
    "jsonPayload.rows>0",
  ])

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }

  depends_on = [google_project_service.enabled]
}

# Window: the same as alert 2 (10 minutes of delay + two 15-minute runs = 40
# minutes, then 5 more empty).
resource "google_monitoring_alert_policy" "no_flow_rows" {
  display_name = "Velib: no 15-minute flow rows saved for 45 minutes"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "No \"flows built\" log line with rows for 45 minutes"

    condition_absent {
      filter   = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.flow_rows_saved.name}\" AND resource.type=\"k8s_container\""
      duration = "300s"

      aggregations {
        alignment_period     = "2400s"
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
    subject   = "Velib collector: no 15-minute flow rows saved for 45 minutes"
    mime_type = "text/markdown"
    content   = <<-EOT
      No collector copy has saved 15-minute flow rows (pickups and returns) for 45 minutes.
      If raw files are still arriving in the bucket, nothing is lost: the flows job builds every missing mark from them once this is fixed.

      Check, in order:
      1. What does the flows job log? `kubectl -n velib logs deploy/collector -c collector --since=1h | grep -E 'flows|job_'`
      2. Did the 15-minute station rows stop too? Then start with that alert's steps (database, bucket).
      3. Are raw files arriving? List the newest files under `velib/station_status/` in the bucket.
    EOT
  }
}

# Alert 5: no new hour was added to the hourly tables. The hourly job runs
# every minute and logs "hours_built" when it writes rows; `new_hours` in that
# line is above 0 when the newest hour moved on, which happens once an hour (at
# about 7 and a half minutes past). A line that only repairs the newest hour has
# new_hours=0 and is not counted.
#
# The hourly job waits for the 15-minute rows, so when those stop, alerts 2 and
# 4 email first (about 50 minutes after the last row) and this one follows.
# What only this alert sees is the hourly job itself failing while the
# 15-minute rows keep coming. Nothing is lost in that case: the job builds
# every missing hour once it works again.
#
# Measured in a fire drill on 13 Dec 2026: Google opened the incident, which is
# when it sends the email, 2 hours 20 minutes after the last counted line. That
# is the rule's 135 minutes plus 4 and a half that Google took.
resource "google_logging_metric" "hourly_rows_built" {
  name        = "velib_hourly_rows_built"
  description = "Runs of the hourly job that added a new hour to the hourly tables, counted from the collector's logs."

  filter = join(" AND ", [
    "resource.type=\"k8s_container\"",
    "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
    "resource.labels.namespace_name=\"velib\"",
    "jsonPayload.event=\"hours_built\"",
    "jsonPayload.new_hours>0",
  ])

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }

  depends_on = [google_project_service.enabled]
}

# Window: 10 minutes of delay + two hourly runs = 130 minutes, then 5 more empty.
resource "google_monitoring_alert_policy" "no_hourly_rows" {
  display_name = "Velib: no new hourly rows for 2 hours 15 minutes"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "No \"hours built\" log line with a new hour for 2 hours 15 minutes"

    condition_absent {
      filter   = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.hourly_rows_built.name}\" AND resource.type=\"k8s_container\""
      duration = "300s"

      aggregations {
        alignment_period     = "7800s"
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
    subject   = "Velib collector: no new hourly rows for 2 hours 15 minutes"
    mime_type = "text/markdown"
    content   = <<-EOT
      No collector copy has added a new hour to the hourly tables (`station_hourly` and the two built from it) for 2 hours 15 minutes.
      The forecasts read these tables, so they are working from old data. Nothing is lost: the hourly job builds every missing hour once this is fixed.

      Check, in order:
      1. Did the 15-minute rows or flow rows stop too? Then start with those alerts: the hourly job waits for both.
      2. What does the hourly job log? `kubectl -n velib logs deploy/collector -c collector --since=3h | grep -E 'hourly|hours_built|job_'`
      3. Is the database up? See the database steps of the 15-minute rows alert.
    EOT
  }
}

# Alert 3: no weather forecast was saved. Each collector copy logs
# "weather_rows_built" with the number of forecast rows, once an hour.
resource "google_logging_metric" "weather_rows_saved" {
  name        = "velib_weather_rows_saved"
  description = "Hourly weather runs that saved forecast rows, counted from the collector's logs."

  filter = join(" AND ", [
    "resource.type=\"k8s_container\"",
    "resource.labels.cluster_name=\"${google_container_cluster.main.name}\"",
    "resource.labels.namespace_name=\"velib\"",
    "jsonPayload.event=\"weather_rows_built\"",
    "jsonPayload.forecasts>0",
  ])

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }

  depends_on = [google_project_service.enabled]
}

# Window: 10 minutes of delay + two hourly runs = 130 minutes at least. We use
# 175 minutes, then 5 more empty: the email goes 3 hours after the last saved
# forecast, which is two missed runs (the third may still be on its way).
resource "google_monitoring_alert_policy" "no_weather_rows" {
  display_name = "Velib: no weather forecast saved for 3 hours"
  combiner     = "OR"
  severity     = "WARNING"

  conditions {
    display_name = "No \"weather rows built\" log line with rows for 3 hours"

    condition_absent {
      filter   = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.weather_rows_saved.name}\" AND resource.type=\"k8s_container\""
      duration = "300s"

      aggregations {
        alignment_period     = "10500s"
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
    subject   = "Velib collector: no weather forecast saved for 3 hours"
    mime_type = "text/markdown"
    content   = <<-EOT
      No collector copy has saved weather forecast rows for 3 hours (the fetch runs once an hour, at :50).

      Check, in order:
      1. What does the weather job log? `kubectl -n velib logs deploy/collector -c collector --since=3h | grep -E 'weather|job_'`
      2. Is Open-Meteo answering? Open its forecast address in a browser.
      3. Is the database up? See the database steps of the 15-minute rows alert.
    EOT
  }
}
