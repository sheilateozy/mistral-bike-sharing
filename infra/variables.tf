# The settings that differ between one deployment and another.
# Real values go in terraform.tfvars, which Git ignores.
# terraform.tfvars.example shows the shape.

variable "project_id" {
  description = "ID of the Google Cloud project that holds everything."
  type        = string
}

variable "region" {
  description = "Google Cloud region for every resource. Paris, because the client and its riders are there."
  type        = string
  default     = "europe-west9"
}

variable "protect_data" {
  description = <<-EOT
    Guards against deleting the things that hold data: the database, the cluster,
    and the raw-files bucket once it has files in it. While true, `terraform destroy`
    refuses to remove them.
    To tear everything down, set it to false, run `terraform apply`, then `terraform destroy`.
  EOT
  type        = bool
  default     = true
}

variable "alert_email" {
  description = "Email address that alerts are sent to. Set it in terraform.tfvars, which Git ignores."
  type        = string
  sensitive   = true # keeps the address out of plan output and CI logs
}
