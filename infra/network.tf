# The private network everything sits on, and the two paths in and out of it:
#   - a private link to Google's managed services, so the database has no public address;
#   - Cloud NAT, the one shared exit to the internet for machines with no public address.

resource "google_compute_network" "main" {
  name = "velib"

  # We name the one subnet we need ourselves. Auto mode would create one in every region.
  auto_create_subnetworks = false

  depends_on = [google_project_service.enabled]
}

resource "google_compute_subnetwork" "cluster" {
  name          = "velib-cluster"
  network       = google_compute_network.main.id
  region        = var.region
  ip_cidr_range = "10.0.0.0/20" # the cluster's machines

  # Machines without a public address can still reach Google's own services
  # (the bucket, the image store, logging) without going through Cloud NAT.
  private_ip_google_access = true

  # Kubernetes gives every pod and every service its own address, from these two ranges.
  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = "10.16.0.0/16"
  }

  secondary_ip_range {
    range_name    = "services"
    ip_cidr_range = "10.32.0.0/20"
  }
}

# --- Private link to the database (private services access) ---
# Cloud SQL runs in a network that Google owns. We reserve a block of private
# addresses for it and peer the two networks, so the database gets an address from
# that block and is reachable only from inside our network.

resource "google_compute_global_address" "google_services" {
  name          = "velib-google-services"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 20
  network       = google_compute_network.main.id
}

resource "google_service_networking_connection" "google_services" {
  network                 = google_compute_network.main.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.google_services.name]

  # Teardown only. After a database is deleted, Google keeps using this link for
  # a while and refuses to delete it, which would also block deleting the network.
  # With this setting `terraform destroy` removes the peering itself in that case.
  # Terraform always deletes the database before it gets here.
  deletion_policy = "REMOVE_PEERING"

  depends_on = [google_project_service.enabled]
}

# --- The shared exit to the internet (Cloud NAT) ---
# The cluster's machines have no public addresses, so nothing on the internet can
# reach them. Their outgoing calls (the Vélib' feed, Open-Meteo) leave through here.

resource "google_compute_router" "main" {
  name    = "velib"
  network = google_compute_network.main.id
  region  = var.region
}

resource "google_compute_router_nat" "main" {
  name   = "velib"
  router = google_compute_router.main.name
  region = var.region

  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"

  log_config {
    enable = true
    filter = "ERRORS_ONLY"
  }
}
