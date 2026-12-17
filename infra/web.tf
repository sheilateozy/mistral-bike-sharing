# The activity page in the cloud: one Cloud Run service in Paris that shows the
# agent's runs, read-only. src/velib/web/README.md has the order to set it up, the
# check, and how to undo it.
#
#   - Private until var.web_public is true: then anyone with the run.app address may
#     open it, with no sign-in. Search engines are told not to list it.
#   - Its own image (docker/web.Dockerfile), named by digest in var.web_image, which
#     scripts/release/web_image.sh writes. With no image named, there is no service.
#   - It reads the live database as the `web` login (logins.tf), whose role reads
#     the eight tables the page shows and nothing else. Both weeks read live.
#   - The database takes connections only through Google's Auth Proxy (database.tf,
#     connector_enforcement), so the proxy runs beside the page in the same instance,
#     and reaches the database's private address over Direct VPC egress from a
#     small subnet of its own.
#   - It stays up until someone removes it: nothing here expires.
#
# Docs used (read 16 December 2026):
#   https://cloud.google.com/run/docs/configuring/vpc-direct-vpc
#   https://cloud.google.com/run/docs/deploying#sidecars
#   https://cloud.google.com/run/docs/configuring/services/cpu
#   https://cloud.google.com/run/docs/configuring/cpu-allocation
#   https://cloud.google.com/run/docs/configuring/healthchecks
#   https://cloud.google.com/run/docs/configuring/services/secrets
#   https://cloud.google.com/run/docs/securing/managing-access
#   https://cloud.google.com/sql/docs/postgres/connect-auth-proxy

variable "web_image" {
  description = <<-EOT
    The activity page's image, by digest (…/velib/web@sha256:…). scripts/release/web_image.sh
    writes it to web_image.auto.tfvars, which Git ignores. Null: no Cloud Run service.
  EOT
  type        = string
  default     = null

  validation {
    condition     = var.web_image == null || can(regex("@sha256:[0-9a-f]{64}$", var.web_image))
    error_message = "Name the image by its digest (…@sha256:…), so the exact bytes that were built run."
  }
}

variable "web_public" {
  description = <<-EOT
    Whether anyone may open the activity page with no sign-in. Off until the owner's
    separate go; while off, only accounts with roles/run.invoker can open it.
  EOT
  type        = bool
  default     = false
}

locals {
  # The proxy's image: the very one the cluster's jobs run (deploy/), so there is
  # one version to look after. Move them together.
  cloud_sql_proxy_image = "gcr.io/cloud-sql-connectors/cloud-sql-proxy:2.28.2@sha256:e2f76afa419dafa07229fdfe7dfaf5814f68c6e4b82658669ef187d90c9c55d0"
}

# The page's own Google identity: it may read its one password and connect through
# the proxy, and nothing else.
resource "google_service_account" "web" {
  account_id   = "velib-web"
  display_name = "The activity page (Cloud Run)"

  depends_on = [google_project_service.enabled]
}

resource "google_secret_manager_secret_iam_member" "web_password" {
  secret_id = google_secret_manager_secret.login_password["web"].id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.web.member
}

# What the proxy needs to reach the database (cloudsql.instances.connect), for this
# one instance only: Cloud SQL grants roles at project level, and the condition limits
# it to the instance. It only opens the path: the page still logs in with the `web`
# login's password, and the database checks it.
# https://cloud.google.com/sql/docs/postgres/iam-conditions
resource "google_project_iam_member" "web_sql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = google_service_account.web.member

  condition {
    title       = "velib-db only"
    description = "The activity page's proxy may reach the one database instance."
    expression  = "resource.name == 'projects/${var.project_id}/instances/${google_sql_database_instance.main.name}' && resource.type == 'sqladmin.googleapis.com/Instance'"
  }
}

# Direct VPC egress gives each instance addresses from this subnet: 2 per instance,
# kept up to 20 minutes after it stops. A /26 (64 addresses) is the smallest Cloud Run
# takes, and plenty for 2 instances. The range sits away from the cluster's and from
# the database's peered range; Google refuses an overlap at apply time.
resource "google_compute_subnetwork" "web" {
  name          = "velib-web"
  network       = google_compute_network.main.id
  region        = var.region
  ip_cidr_range = "10.250.0.0/26"

  # Only private addresses go through this subnet (egress PRIVATE_RANGES_ONLY below),
  # so the proxy reaches Google's APIs the normal way. This keeps them reachable
  # should anything for Google come this way too.
  private_ip_google_access = true
}

resource "google_cloud_run_v2_service" "web" {
  count = var.web_image == null ? 0 : 1

  name     = "velib-web"
  location = var.region

  # Reached at its run.app address. Who may open it is the IAM check below.
  ingress              = "INGRESS_TRAFFIC_ALL"
  invoker_iam_disabled = var.web_public

  # It holds no data, and undoing it means removing it (the README's undo step).
  deletion_protection = false

  # Always one copy warm, so the first visitor never waits for a start; at most two,
  # so the page never holds more than 8 database connections (2 x 4).
  scaling {
    min_instance_count = 1
    max_instance_count = 2
  }

  template {
    service_account       = google_service_account.web.email
    execution_environment = "EXECUTION_ENVIRONMENT_GEN2"
    # A page read is a few short queries; the server stops each after 10 s.
    timeout = "30s"

    vpc_access {
      # Only private addresses (the database) go through the subnet; the rest
      # leaves as usual.
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        network    = google_compute_network.main.id
        subnetwork = google_compute_subnetwork.web.id
      }
    }

    containers {
      name  = "page"
      image = var.web_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        # Request-based billing: CPU is paid for only while a request runs.
        cpu_idle          = true
        startup_cpu_boost = true
      }

      env {
        name  = "WEB_SOURCES"
        value = jsonencode(["development", "live"])
      }
      # The proxy beside it; the parts make the URL, so no password sits in a variable.
      env {
        name  = "WEB_DATABASE_HOST"
        value = "127.0.0.1"
      }
      env {
        name  = "WEB_DATABASE_PORT"
        value = "5432"
      }
      env {
        name  = "WEB_DATABASE_NAME"
        value = google_sql_database.velib.name
      }
      env {
        name  = "WEB_DATABASE_USER"
        value = "web"
      }
      env {
        name = "WEB_DATABASE_PASSWORD"
        value_source {
          secret_key_ref {
            secret = google_secret_manager_secret.login_password["web"].secret_id
            # Pinned, as the docs advise for variables: a new password reaches the
            # page with the next apply, which makes a new revision.
            version = google_secret_manager_secret_version.login_password["web"].version
          }
        }
      }

      # /api/health answers without the database, so a slow database never
      # restarts the page.
      startup_probe {
        http_get {
          path = "/api/health"
          port = 8080
        }
        period_seconds    = 2
        timeout_seconds   = 2
        failure_threshold = 15
      }
      liveness_probe {
        http_get {
          path = "/api/health"
          port = 8080
        }
        period_seconds    = 30
        timeout_seconds   = 5
        failure_threshold = 3
      }

      # The page starts once the proxy says it is ready.
      depends_on = ["cloud-sql-proxy"]
    }

    containers {
      name  = "cloud-sql-proxy"
      image = local.cloud_sql_proxy_image
      args = [
        "--private-ip",
        # Fetches connection info only when needed: Cloud Run throttles the CPU between
        # requests, so a background refresh can't be relied on.
        "--lazy-refresh",
        "--address=127.0.0.1",
        "--port=5432",
        "--health-check",
        "--http-address=0.0.0.0",
        "--http-port=9090",
        "--structured-logs",
        google_sql_database_instance.main.connection_name,
      ]

      resources {
        # A whole vCPU: below 1, Cloud Run allows only one request at a time.
        # 512 MiB is the smallest the second generation takes.
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle          = true
        startup_cpu_boost = true
      }

      startup_probe {
        http_get {
          path = "/startup"
          port = 9090
        }
        period_seconds    = 2
        timeout_seconds   = 2
        failure_threshold = 15
      }
    }
  }

  depends_on = [
    google_project_service.enabled,
    google_secret_manager_secret_iam_member.web_password,
    google_project_iam_member.web_sql_client,
    google_sql_user.login,
  ]
}

output "web_url" {
  description = "The activity page's run.app address (null until var.web_image is set)."
  value       = one(google_cloud_run_v2_service.web[*].uri)
}

output "web_public" {
  description = "Whether anyone may open the activity page with no sign-in."
  value       = var.web_public
}
