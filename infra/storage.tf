# The bucket for raw files: every Vélib' and weather answer exactly as fetched.
# It's the one thing that can never be fetched again, so it's the most protected.

resource "google_storage_bucket" "raw" {
  # Bucket names are unique across all of Google Cloud, so the project ID goes in.
  name     = "${var.project_id}-velib-raw"
  location = var.region

  storage_class = "STANDARD"

  # Access is decided by IAM roles on the bucket only, never by per-file lists,
  # and nothing in it can ever be made public by mistake.
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  # The collector only ever creates new names. If a bug or a person overwrites or
  # deletes a file anyway, these two keep the old copy: versioning keeps replaced
  # files, and soft delete keeps deleted ones for 7 days.
  versioning {
    enabled = true
  }

  soft_delete_policy {
    retention_duration_seconds = 7 * 24 * 60 * 60
  }

  # Replaced copies are mistakes, not history. Drop them after 30 days.
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 30
    }
    action {
      type = "Delete"
    }
  }

  # While protect_data is true, Terraform refuses to delete a bucket with files in it.
  force_destroy = !var.protect_data

  depends_on = [google_project_service.enabled]
}
