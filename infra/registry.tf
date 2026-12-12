# The image store. We build the collector's container image and push it here.
# The cluster downloads it from here.

resource "google_artifact_registry_repository" "images" {
  repository_id = "velib"
  location      = var.region
  format        = "DOCKER"
  description   = "Container images for the Vélib' data collector."

  # A tag, once pushed, can never point at a different image. Each image is tagged
  # with its Git commit, so "what is running" always maps to one exact commit.
  docker_config {
    immutable_tags = true
  }

  # Old images cost storage. Keep the newest 10 of each image and delete the rest
  # once they are a week old.
  cleanup_policies {
    id     = "keep-newest-10"
    action = "KEEP"
    most_recent_versions {
      keep_count = 10
    }
  }

  cleanup_policies {
    id     = "delete-older-than-a-week"
    action = "DELETE"
    condition {
      older_than = "7d"
    }
  }

  depends_on = [google_project_service.enabled]
}
