# Which versions of Terraform and of the Google plugin this folder is written for.
# "~> 8.12" means: 8.12 or any later 8.x, never 9. The exact version in use is
# recorded in .terraform.lock.hcl, which is committed so every run uses the same one.

terraform {
  required_version = "~> 1.17"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
    # Makes the two database passwords. 3.7 is the first version that can make one
    # without writing it to the state file (an "ephemeral" resource).
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }
}
