# The Kubernetes cluster that runs our containers. "Autopilot" means Google owns
# and manages the machines: we never create a server. We say what each container
# needs, and pay for exactly that. An Autopilot cluster always spans every zone of
# its region, so two copies of a program can sit in two different zones.

#trivy:ignore:GCP-0061 # an authorized-networks list guards the control plane's IP addresses, and those are switched off below
resource "google_container_cluster" "main" {
  name     = "velib"
  location = var.region

  enable_autopilot = true

  network    = google_compute_network.main.id
  subnetwork = google_compute_subnetwork.cluster.id

  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }

  # Machines get private addresses only. Their outgoing calls use Cloud NAT (network.tf).
  private_cluster_config {
    enable_private_nodes = true
  }

  # How people and tools reach the cluster's control plane (kubectl, CI).
  # Only through its DNS name, where Google checks the caller's Google identity
  # and permissions on every request. The control plane's raw IP addresses are
  # switched off, so there is no address list to keep up to date and no open port.
  control_plane_endpoints_config {
    dns_endpoint_config {
      allow_external_traffic = true
    }
    ip_endpoints_config {
      enabled = false
    }
  }

  # The machines run as their own narrow identity (identity.tf), not the
  # project's default one.
  cluster_autoscaling {
    auto_provisioning_defaults {
      service_account = google_service_account.nodes.email
      oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    }
  }

  # Google upgrades Kubernetes for us. "REGULAR" gets versions after they have
  # run for a while on the faster track.
  release_channel {
    channel = "REGULAR"
  }

  # While protect_data is true, Terraform refuses to delete the cluster.
  deletion_protection = var.protect_data

  depends_on = [
    google_project_service.enabled,
    google_project_iam_member.nodes_default_role,
  ]
}
