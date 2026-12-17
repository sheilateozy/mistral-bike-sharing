# Building container images in Cloud Build. scripts/release/forecast_backfill.sh uploads
# the source to a bucket and starts docker/forecast.cloudbuild.yaml, which builds
# the forecast image and pushes it to the image store (registry.tf).
#
# The build runs as its own service account, with only what a build needs,
# instead of Cloud Build's default identity. No key file exists for it: Cloud
# Build hands the identity to the build by itself.
# https://cloud.google.com/build/docs/securing-builds/configure-user-specified-service-accounts

resource "google_service_account" "build" {
  account_id   = "velib-build"
  display_name = "Velib image builds"

  depends_on = [google_project_service.enabled]
}

# Push images to our one image store, and nothing else in Artifact Registry.
resource "google_artifact_registry_repository_iam_member" "build_push_images" {
  repository = google_artifact_registry_repository.images.name
  location   = google_artifact_registry_repository.images.location
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.build.member
}

# Write the build's log to Cloud Logging. The build config sets
# `logging: CLOUD_LOGGING_ONLY`, which a build with its own service account needs.
resource "google_project_iam_member" "build_write_logs" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = google_service_account.build.member
}

# Where `gcloud builds submit` uploads the source (--gcs-source-staging-dir).
# Without it, gcloud would use or create gs://<project>_cloudbuild, which
# Terraform doesn't manage and which would keep every upload for good.
resource "google_storage_bucket" "build_source" {
  # Bucket names are unique across all of Google Cloud, so the project ID goes in.
  name     = "${var.project_id}-velib-build-source"
  location = var.region

  storage_class = "STANDARD"

  # Access is decided by IAM roles on the bucket only, and nothing in it can be
  # made public.
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  # An upload is only needed while its build runs. Delete it after a week, and
  # don't keep deleted copies: they can always be uploaded again from Git.
  lifecycle_rule {
    condition {
      age = 7
    }
    action {
      type = "Delete"
    }
  }

  soft_delete_policy {
    retention_duration_seconds = 0
  }

  # Nothing in here is worth keeping, so `terraform destroy` may empty it.
  force_destroy = true

  depends_on = [google_project_service.enabled]
}

# Read the uploaded source, in this bucket only.
resource "google_storage_bucket_iam_member" "build_read_source" {
  bucket = google_storage_bucket.build_source.name
  role   = "roles/storage.objectViewer"
  member = google_service_account.build.member
}
