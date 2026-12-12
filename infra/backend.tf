# Where Terraform keeps its state: its record of what it has created.
# The state lives in a private, versioned Cloud Storage bucket, not on a laptop,
# so it survives a lost machine and a second person can run Terraform safely.
#
# The bucket's name isn't written here, because bucket names are global and each
# Google Cloud project needs its own. Pass it once when you initialise:
#
#   terraform init -backend-config=backend.hcl
#
# backend.hcl.example shows the one line that file holds.

terraform {
  backend "gcs" {
    prefix = "velib/infra"
  }
}
