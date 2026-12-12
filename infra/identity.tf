# Who the programs are, and what each may do. A service account is a login for a
# program, not a person. No key file exists for either one: the cluster hands the
# identity to the right containers by itself.

# --- The cluster's machines ---
# Their own identity, with only what a machine needs: write logs and metrics, and
# download our images. Without this they would use the project's default identity,
# which may edit almost everything in the project.

resource "google_service_account" "nodes" {
  account_id   = "velib-nodes"
  display_name = "Velib cluster machines"

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_member" "nodes_default_role" {
  project = var.project_id
  role    = "roles/container.defaultNodeServiceAccount"
  member  = google_service_account.nodes.member
}

resource "google_artifact_registry_repository_iam_member" "nodes_pull_images" {
  repository = google_artifact_registry_repository.images.name
  location   = google_artifact_registry_repository.images.location
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.nodes.member
}

# --- The collector ---

resource "google_service_account" "collector" {
  account_id   = "velib-collector"
  display_name = "Velib data collector"

  depends_on = [google_project_service.enabled]
}

# Lets the collector's Kubernetes identity (namespace "velib", service account
# "collector") act as this Google identity. deploy/ holds the Kubernetes side.
resource "google_service_account_iam_member" "collector_from_cluster" {
  service_account_id = google_service_account.collector.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[velib/collector]"

  # The identity pool named above only exists once the project has a cluster.
  depends_on = [google_container_cluster.main]
}

# Raw files: create new ones and read them back. Neither role can delete or
# replace a file, so "the collector never overwrites a raw file" is enforced by
# Google, not only by our code.
resource "google_storage_bucket_iam_member" "collector_create_raw" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.objectCreator"
  member = google_service_account.collector.member
}

resource "google_storage_bucket_iam_member" "collector_read_raw" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.objectViewer"
  member = google_service_account.collector.member
}

# Database: open a connection through the Cloud SQL Auth Proxy, and log in as
# itself. What it may do inside the database is set on its database user.
resource "google_project_iam_member" "collector_sql_connect" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = google_service_account.collector.member
}

resource "google_project_iam_member" "collector_sql_login" {
  project = var.project_id
  role    = "roles/cloudsql.instanceUser"
  member  = google_service_account.collector.member
}
