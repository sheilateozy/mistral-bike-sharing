# Google Cloud keeps each product switched off until a project asks for it.
# This turns on the ones this system uses. Every other file depends on these.

locals {
  apis = [
    "artifactregistry.googleapis.com",  # stores our container images
    "cloudbuild.googleapis.com",        # builds the forecast image (build.tf)
    "compute.googleapis.com",           # the network the cluster and database sit on
    "container.googleapis.com",         # Kubernetes (GKE)
    "iam.googleapis.com",               # service accounts and their permissions
    "iamcredentials.googleapis.com",    # lets a pod act as its Google service account
    "logging.googleapis.com",           # logs
    "monitoring.googleapis.com",        # alerts
    "run.googleapis.com",               # Cloud Run: the activity page (web.tf)
    "secretmanager.googleapis.com",     # keeps the two database passwords
    "servicenetworking.googleapis.com", # the private link between the cluster and the database
    "sqladmin.googleapis.com",          # Cloud SQL (Postgres)
    "storage.googleapis.com",           # the raw-files bucket
  ]
}

resource "google_project_service" "enabled" {
  for_each = toset(local.apis)

  service = each.value

  # `terraform destroy` leaves the APIs on. Switching one off can break other
  # things in the project, and an API that is on but unused costs nothing.
  disable_on_destroy = false
}
