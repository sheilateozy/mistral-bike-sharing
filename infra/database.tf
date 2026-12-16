# The database: PostgreSQL 17, run by Google (Cloud SQL). It holds the tidy rows.
# It has a private address only, a standby in a second zone, and daily backups.

resource "google_sql_database_instance" "main" {
  # Google blocks a deleted instance's name for about a week. To rebuild the
  # database sooner than that after a `terraform destroy`, change this name.
  name             = "velib-db"
  region           = var.region
  database_version = "POSTGRES_17"

  # While protect_data is true, Terraform refuses to delete the database...
  deletion_protection = var.protect_data

  settings {
    edition = "ENTERPRISE"       # the standard edition; PostgreSQL 16+ defaults to the pricier one
    tier    = "db-custom-1-3840" # 1 CPU, 3.75 GB of memory

    # The standby: a second copy in another zone, kept identical. If the first
    # zone fails, Google switches to it by itself and the address stays the same.
    availability_type = "REGIONAL"

    disk_type             = "PD_SSD"
    disk_size             = 20 # GB
    disk_autoresize       = true
    disk_autoresize_limit = 50 # GB: a full disk stops the database, a runaway one costs money

    # ...and so does Google's own API, whoever asks.
    deletion_protection_enabled = var.protect_data

    # Only the Cloud SQL Auth Proxy (or Google's connector libraries) may connect.
    # Both prove the caller's Google identity and encrypt the link. The proxy runs
    # next to each collector: see deploy/base/collector.yaml.
    connector_enforcement = "REQUIRED"

    ip_configuration {
      ipv4_enabled    = false # no public address
      private_network = google_compute_network.main.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }

    # A backup every night, the last 7 kept. Protects against bad or deleted data,
    # which the standby does not: a wrong delete is copied to the standby at once.
    # Point-in-time recovery also keeps the change log, so the database can be
    # restored to any second of the last 7 days.
    backup_configuration {
      enabled                        = true
      start_time                     = "02:00" # UTC: the quiet hours in Paris
      point_in_time_recovery_enabled = true
      transaction_log_retention_days = 7

      backup_retention_settings {
        retained_backups = 7
      }
    }

    # Google may restart the database for maintenance. Sunday 03:00 UTC is the
    # quietest hour for a bike network.
    maintenance_window {
      day          = 7
      hour         = 3
      update_track = "stable"
    }

    # The collector logs in with its Google identity and has no password. Two
    # other logins, "agent" and "llm_station", do have one: see logins.tf for why.
    database_flags {
      name  = "cloudsql.iam_authentication"
      value = "on"
    }
  }

  # The private address comes from the private link, so that must exist first.
  depends_on = [google_service_networking_connection.google_services]
}

resource "google_sql_database" "velib" {
  name     = "velib"
  instance = google_sql_database_instance.main.name

  # On `terraform destroy`, don't drop the database on its own (that fails while
  # a collector is still connected). It goes away with the instance.
  deletion_policy = "ABANDON"
}

# The collector's database login: its Google service account. The name is the
# account's email without ".gserviceaccount.com", which is how Cloud SQL names
# such users in PostgreSQL.
resource "google_sql_user" "collector" {
  name     = trimsuffix(google_service_account.collector.email, ".gserviceaccount.com")
  instance = google_sql_database_instance.main.name
  type     = "CLOUD_IAM_SERVICE_ACCOUNT"

  # A new login may do nothing by default. This Cloud SQL role lets it create
  # and own its tables in the "velib" database. It is wider than the collector
  # needs (it could also create other databases and roles), a trade-off taken on
  # purpose: it is the one way to grant table rights with no password-holding
  # admin user existing at all.
  database_roles = ["cloudsqlsuperuser"]

  # Google's API refuses to delete a PostgreSQL user that owns tables. On
  # `terraform destroy`, just forget this user: it goes away with the instance.
  deletion_policy = "ABANDON"
}
