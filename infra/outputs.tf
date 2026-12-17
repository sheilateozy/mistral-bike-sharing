# Values the deploy step needs: scripts/release/deploy.sh reads them with `terraform output`.

output "region" {
  description = "Region everything runs in."
  value       = var.region
}

output "cluster_name" {
  description = "Name of the Kubernetes cluster."
  value       = google_container_cluster.main.name
}

output "image_repository" {
  description = "Where to push container images: <this>/<image name>:<tag>."
  value       = "${google_artifact_registry_repository.images.location}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "build_service_account" {
  description = "The image builds' service account, as gcloud builds submit --service-account takes it: projects/<project>/serviceAccounts/<email>."
  value       = google_service_account.build.id
}

output "build_source_bucket" {
  description = "Bucket that gcloud builds submit uploads the build's source to (--gcs-source-staging-dir)."
  value       = google_storage_bucket.build_source.name
}

output "raw_bucket" {
  description = "Name of the bucket that holds the raw files."
  value       = google_storage_bucket.raw.name
}

output "collector_service_account" {
  description = "Email of the collector's Google service account."
  value       = google_service_account.collector.email
}

output "database_connection_name" {
  description = "The database's connection name, which the Cloud SQL Auth Proxy takes: project:region:instance."
  value       = google_sql_database_instance.main.connection_name
}

output "database_name" {
  description = "Name of the PostgreSQL database inside the instance."
  value       = google_sql_database.velib.name
}

output "collector_database_user" {
  description = "The collector's PostgreSQL user name."
  value       = google_sql_user.collector.name
}

output "project_id" {
  description = "The Google Cloud project everything lives in. The deploy script reads it, so no tracked file has to name the project."
  value       = var.project_id
}

output "login_password_secrets" {
  description = "Login name => name of the Secret Manager secret that holds its database password. Names only, never a password."
  value       = { for login, secret in google_secret_manager_secret.login_password : login => secret.secret_id }
}
