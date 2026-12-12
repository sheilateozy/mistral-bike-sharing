# The Google plugin's settings: which project and region every resource goes to
# unless it says otherwise. Terraform signs in with Application Default
# Credentials (`gcloud auth application-default login`), so no key file exists.

provider "google" {
  project = var.project_id
  region  = var.region

  # Added to every resource that supports labels, so the bill can be split by app.
  default_labels = {
    app        = "velib"
    managed-by = "terraform"
  }
}
