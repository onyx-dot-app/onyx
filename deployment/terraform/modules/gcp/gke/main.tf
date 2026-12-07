locals {
  location = coalesce(var.zonal_location, var.region)

  sandbox_kvm_capable = can(regex("^(n2|c3)-", var.sandbox_node_machine_type)) && !var.sandbox_gvisor_enabled
  craft_sandbox_runtime = (
    var.craft_sandbox_runtime != "auto" ? var.craft_sandbox_runtime :
    local.sandbox_kvm_capable ? "firecracker" : "pod"
  )
  sandbox_firecracker = var.enable_sandbox_node_pool && local.craft_sandbox_runtime == "firecracker"
  sandbox_helm_values = yamlencode({
    craft = {
      sandboxRuntime = var.enable_sandbox_node_pool && local.craft_sandbox_runtime == "pod" ? "pod" : "auto"
    }
  })
  sandbox_node_labels = merge(
    { "onyx.app/workload" = "sandbox" },
    local.sandbox_firecracker ? { "onyx.app/kvm" = "true" } : {},
  )
  daemonset_first_pools = local.sandbox_firecracker ? concat(["sandbox"], var.enable_craft_pod_sandbox_node_pool ? ["sandboxpod"] : []) : []
  sandbox_node_taints = concat(
    [{ key = "workload", value = "sandbox", effect = "NO_SCHEDULE" }],
    local.sandbox_firecracker ? [{ key = "onyx.app/kvm", value = "true", effect = "NO_SCHEDULE" }] : [],
  )

  gpu_node_pool = var.enable_gpu_node_pool ? {
    gpu = {
      machine_type   = var.gpu_node_machine_type
      min_count      = 1
      max_count      = 1
      disk_size_gb   = 100
      disk_type      = "pd-balanced"
      labels         = { "onyx.app/gpu" = "true" }
      taints         = [{ key = "nvidia.com/gpu", value = "present", effect = "NO_SCHEDULE" }]
      node_locations = var.gpu_node_locations
    }
  } : {}

  sandbox_node_pool = var.enable_sandbox_node_pool ? {
    sandbox = {
      machine_type   = var.sandbox_node_machine_type
      min_count      = var.sandbox_node_min_count
      max_count      = var.sandbox_node_max_count
      disk_size_gb   = var.sandbox_node_disk_size_gb
      disk_type      = "pd-balanced"
      labels         = local.sandbox_node_labels
      taints         = local.sandbox_node_taints
      node_locations = []
    }
  } : {}

  craft_pod_sandbox_node_pool = local.sandbox_firecracker && var.enable_craft_pod_sandbox_node_pool ? {
    sandboxpod = {
      machine_type   = var.craft_pod_sandbox_node_machine_type
      min_count      = var.craft_pod_sandbox_node_min_count
      max_count      = var.craft_pod_sandbox_node_max_count
      disk_size_gb   = var.sandbox_node_disk_size_gb
      disk_type      = "pd-balanced"
      labels         = { "onyx.app/workload" = "sandbox" }
      taints         = [{ key = "workload", value = "sandbox", effect = "NO_SCHEDULE" }]
      node_locations = []
    }
  } : {}

  node_pools = merge(
    {
      for key, pool in var.node_pools : key => pool
      if key != "index" || var.index_node_pool_enabled
    },
    local.gpu_node_pool,
    local.sandbox_node_pool,
    local.craft_pod_sandbox_node_pool,
  )

  node_service_account_id = length(var.name) <= 24 ? "${var.name}-nodes" : "${substr(var.name, 0, 17)}-${substr(sha1(var.name), 0, 5)}-nodes"

  node_service_account_roles = toset([
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/monitoring.viewer",
    "roles/stackdriver.resourceMetadata.writer",
    "roles/artifactregistry.reader",
  ])

  workload_pool = "${var.project_id}.svc.id.goog"

  workload_google_service_account       = local.sandbox_firecracker
  workload_google_service_account_id    = length(var.name) <= 21 ? "${var.name}-workload" : "${substr(var.name, 0, 15)}-${substr(sha1(var.name), 0, 5)}-workload"
  workload_google_service_account_email = "${local.workload_google_service_account_id}@${var.project_id}.iam.gserviceaccount.com"
  workload_principal                    = "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/${local.workload_pool}/subject/ns/${var.workload_namespace}/sa/${var.workload_service_account_name}"
}

data "google_project" "this" {
  project_id = var.project_id
}


resource "google_service_account" "nodes" {
  project      = var.project_id
  account_id   = local.node_service_account_id
  display_name = "GKE nodes for ${var.name}"
}

resource "google_project_iam_member" "nodes" {
  for_each = local.node_service_account_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.nodes.email}"
}


resource "google_container_cluster" "this" {
  project  = var.project_id
  name     = var.name
  location = local.location

  deletion_protection = var.deletion_protection
  min_master_version  = var.kubernetes_version

  remove_default_node_pool = true
  initial_node_count       = 1

  node_config {
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]

    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }
  }

  network         = var.network_id
  subnetwork      = var.subnet_id
  networking_mode = "VPC_NATIVE"

  ip_allocation_policy {
    cluster_secondary_range_name  = var.pods_range_name
    services_secondary_range_name = var.services_range_name
  }

  datapath_provider = "ADVANCED_DATAPATH"

  release_channel {
    channel = var.release_channel
  }

  workload_identity_config {
    workload_pool = local.workload_pool
  }

  private_cluster_config {
    enable_private_nodes    = true
    enable_private_endpoint = var.private_endpoint_enabled
  }

  dynamic "master_authorized_networks_config" {
    for_each = length(var.master_authorized_networks) > 0 ? [1] : []
    content {
      gcp_public_cidrs_access_enabled = false

      dynamic "cidr_blocks" {
        for_each = var.master_authorized_networks
        content {
          cidr_block   = cidr_blocks.value.cidr_block
          display_name = cidr_blocks.value.display_name
        }
      }
    }
  }

  enable_shielded_nodes = true

  logging_config {
    enable_components = ["SYSTEM_COMPONENTS", "WORKLOADS"]
  }

  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS"]
  }

  gateway_api_config {
    channel = "CHANNEL_STANDARD"
  }

  addons_config {
    http_load_balancing {
      disabled = false
    }

    gce_persistent_disk_csi_driver_config {
      enabled = true
    }
  }

  security_posture_config {
    mode = "BASIC"
  }

  binary_authorization {
    evaluation_mode = "DISABLED"
  }

  resource_labels = var.labels

  lifecycle {
    ignore_changes = [node_config, initial_node_count]
  }

  # Nodes boot as the node account, and without its roles they cannot pull
  # images or ship logs until the grants land.
  depends_on = [google_project_iam_member.nodes]
}

resource "google_container_node_pool" "this" {
  for_each = local.node_pools

  project  = var.project_id
  cluster  = google_container_cluster.this.id
  location = local.location

  # Most node settings cannot change in place. A generated name lets the new
  # pool come up before the old one drains, instead of all of its workloads
  # being evicted at once. Quota has to cover both pools for that time.
  name_prefix = "${each.key}-"

  node_locations = length(each.value.node_locations) > 0 ? each.value.node_locations : null

  initial_node_count = each.value.min_count > 0 && (length(each.value.taints) == 0 || contains(local.daemonset_first_pools, each.key)) ? 1 : 0

  autoscaling {
    total_min_node_count = each.value.min_count
    total_max_node_count = each.value.max_count
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  upgrade_settings {
    strategy        = "SURGE"
    max_surge       = var.node_pool_max_surge
    max_unavailable = 0
  }

  node_config {
    machine_type    = each.value.machine_type
    image_type      = "COS_CONTAINERD"
    disk_size_gb    = each.value.disk_size_gb
    disk_type       = each.value.disk_type
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]

    labels          = each.value.labels
    resource_labels = var.labels

    dynamic "taint" {
      for_each = each.value.taints
      content {
        key    = taint.value.key
        value  = taint.value.value
        effect = taint.value.effect
      }
    }

    dynamic "guest_accelerator" {
      for_each = each.key == "gpu" && var.enable_gpu_node_pool ? [1] : []
      content {
        type  = var.gpu_accelerator_type
        count = var.gpu_accelerator_count

        gpu_driver_installation_config {
          gpu_driver_version = var.gpu_driver_version
        }
      }
    }

    dynamic "sandbox_config" {
      for_each = each.key == "sandbox" && var.enable_sandbox_node_pool && var.sandbox_gvisor_enabled ? [1] : []
      content {
        type = "GVISOR"
      }
    }

    dynamic "advanced_machine_features" {
      for_each = each.key == "sandbox" && local.sandbox_firecracker ? [1] : []
      content {
        threads_per_core             = 0
        enable_nested_virtualization = true
      }
    }

    dynamic "linux_node_config" {
      for_each = each.key == "sandbox" && local.sandbox_firecracker ? [1] : []
      content {
        sysctls = {
          "vm.max_map_count" = "1048576"
        }
      }
    }

    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }

    kubelet_config {
      insecure_kubelet_readonly_port_enabled = "FALSE"
    }
  }

  lifecycle {
    create_before_destroy = true
    ignore_changes        = [initial_node_count]
  }
}


# Created before the service account below, which cannot exist without it. The
# documented Helm install then targets this namespace rather than making its own.
resource "kubernetes_namespace" "workload" {
  count = var.create_workload_namespace ? 1 : 0

  metadata {
    name = var.workload_namespace
  }

  depends_on = [google_container_cluster.this]
}

resource "kubernetes_service_account" "workload" {
  count = var.create_workload_service_account ? 1 : 0

  metadata {
    name = var.workload_service_account_name
    annotations = local.workload_google_service_account ? {
      "iam.gke.io/gcp-service-account" = local.workload_google_service_account_email
    } : null
    namespace = var.create_workload_namespace ? kubernetes_namespace.workload[0].metadata[0].name : var.workload_namespace
  }

  depends_on = [google_container_cluster.this]
}

resource "google_service_account" "workload" {
  count = local.workload_google_service_account ? 1 : 0

  project      = var.project_id
  account_id   = local.workload_google_service_account_id
  display_name = "Onyx workloads for ${var.name}"
}

resource "google_service_account_iam_member" "workload_identity_user" {
  count = local.workload_google_service_account ? 1 : 0

  service_account_id = google_service_account.workload[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${local.workload_pool}[${var.workload_namespace}/${var.workload_service_account_name}]"

  depends_on = [google_container_cluster.this]
}

resource "google_service_account_iam_member" "workload_token_creator" {
  count = local.workload_google_service_account ? 1 : 0

  service_account_id = google_service_account.workload[0].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.workload[0].email}"
}
