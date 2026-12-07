locals {
  cidrs = {
    subnet   = var.subnet_cidr
    pods     = var.pods_cidr
    services = var.services_cidr
  }

  cidrs_valid = alltrue([for c in values(local.cidrs) : can(cidrsubnet(c, 0, 0))])

  overlaps = local.cidrs_valid ? {
    for pair in [["subnet", "pods"], ["subnet", "services"], ["pods", "services"]] :
    "${pair[0]}_${pair[1]}" => (
      cidrhost("${split("/", local.cidrs[pair[0]])[0]}/${min(tonumber(split("/", local.cidrs[pair[0]])[1]), tonumber(split("/", local.cidrs[pair[1]])[1]))}", 0) ==
      cidrhost("${split("/", local.cidrs[pair[1]])[0]}/${min(tonumber(split("/", local.cidrs[pair[0]])[1]), tonumber(split("/", local.cidrs[pair[1]])[1]))}", 0)
    )
  } : {}

  pods_range_name     = "${var.name}-pods"
  services_range_name = "${var.name}-services"
}

resource "google_compute_network" "this" {
  name                    = "${var.name}-vpc"
  project                 = var.project_id
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
}

resource "google_compute_subnetwork" "this" {
  name          = "${var.name}-subnet"
  project       = var.project_id
  region        = var.region
  network       = google_compute_network.this.id
  ip_cidr_range = var.subnet_cidr

  private_ip_google_access = true

  secondary_ip_range {
    range_name    = local.pods_range_name
    ip_cidr_range = var.pods_cidr
  }

  secondary_ip_range {
    range_name    = local.services_range_name
    ip_cidr_range = var.services_cidr
  }

  lifecycle {
    precondition {
      condition     = !contains(values(local.overlaps), true)
      error_message = "subnet_cidr, pods_cidr and services_cidr must not overlap. Overlapping pairs: ${join(", ", [for k, v in local.overlaps : k if v])}."
    }
  }

  dynamic "log_config" {
    for_each = var.enable_flow_logs ? [1] : []
    content {
      aggregation_interval = "INTERVAL_5_SEC"
      flow_sampling        = var.flow_log_sampling
      metadata             = "INCLUDE_ALL_METADATA"
    }
  }
}

resource "google_compute_router" "this" {
  name    = "${var.name}-router"
  project = var.project_id
  region  = var.region
  network = google_compute_network.this.id
}

resource "google_compute_router_nat" "this" {
  name                               = "${var.name}-nat"
  project                            = var.project_id
  region                             = var.region
  router                             = google_compute_router.this.name
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "LIST_OF_SUBNETWORKS"

  subnetwork {
    name                    = google_compute_subnetwork.this.id
    source_ip_ranges_to_nat = ["ALL_IP_RANGES"]
  }

  enable_dynamic_port_allocation      = true
  enable_endpoint_independent_mapping = false
  min_ports_per_vm                    = 64
  max_ports_per_vm                    = 4096

  log_config {
    enable = true
    filter = "ERRORS_ONLY"
  }
}


resource "google_compute_global_address" "private_service_access" {
  name          = "${var.name}-psa"
  project       = var.project_id
  network       = google_compute_network.this.id
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = var.psa_prefix_length
  labels        = var.labels
}

resource "google_service_networking_connection" "this" {
  network                 = google_compute_network.this.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.private_service_access.name]
  deletion_policy         = "DELETE"
}
