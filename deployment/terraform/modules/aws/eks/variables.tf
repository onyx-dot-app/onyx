variable "cluster_name" {
  type        = string
  description = "The name of the cluster"
}

variable "cluster_version" {
  type        = string
  description = "The EKS version of the cluster"
  default     = "1.33"
}

variable "vpc_id" {
  type        = string
  description = "The ID of the VPC"
}

variable "subnet_ids" {
  type        = list(string)
  description = "The IDs of the subnets"
}

variable "public_cluster_enabled" {
  type        = bool
  description = "Whether to enable public cluster access"
  default     = true
}

variable "private_cluster_enabled" {
  type        = bool
  description = "Whether to enable private cluster access"
  default     = true
}

variable "cluster_endpoint_public_access_cidrs" {
  type        = list(string)
  description = "List of CIDR blocks allowed to access the public EKS API endpoint. Empty denies all public access; set this if public_cluster_enabled is true."
  default     = []
}

variable "main_node_instance_types" {
  type        = list(string)
  description = "Instance types for the main node group"
  default     = ["m7i.4xlarge"]
}

variable "vespa_node_enabled" {
  type        = bool
  description = "Whether to create the dedicated document-index node group (legacy `vespa` name). Disable when the index runs off-cluster (managed OpenSearch) or fits on the main node group."
  default     = true
}

variable "vespa_node_instance_types" {
  type        = list(string)
  description = "Instance types for the dedicated document-index node group"
  default     = ["m6i.2xlarge"]
}

variable "vespa_node_subnet_ids" {
  type        = list(string)
  description = "Subnet IDs for the dedicated document-index node group (must be in same AZ as the index PV). If not specified, uses all cluster subnets."
  default     = []
}

variable "main_node_subnet_ids" {
  type        = list(string)
  description = "Subnet IDs for the main node group. If not specified, uses all cluster subnets. Pin to private subnets to keep node egress on the NAT EIP across replacements."
  default     = []
}

variable "main_node_min_size" {
  type        = number
  description = "Minimum number of nodes in the main node group. The cluster-autoscaler will not scale below this, so raise it to guarantee always-on baseline capacity for bursty workloads. Null keeps the node-group default."
  default     = null
}

variable "vespa_node_disk_size_gb" {
  type        = number
  description = "Root EBS volume (GiB) for the dedicated document-index node. Null keeps the node-group default."
  default     = null
}

variable "main_node_max_size" {
  type        = number
  description = "Maximum number of nodes the main node group may scale up to. Null keeps the node-group default."
  default     = null
}

variable "enable_gpu_node" {
  type        = bool
  description = "Whether to create a dedicated, tainted GPU node group for the embedding model server. Opt-in per customer."
  default     = false

  validation {
    condition     = !var.enable_gpu_node || !contains(keys(var.eks_managed_node_groups), "gpu")
    error_message = "enable_gpu_node injects a node group under the key \"gpu\", which eks_managed_node_groups already defines. Rename your group so the GPU group does not replace it."
  }
}

variable "gpu_node_instance_types" {
  type        = list(string)
  description = "Instance types for the GPU node group. g4dn.xlarge (1x NVIDIA T4) is sufficient for the embedding model."
  default     = ["g4dn.xlarge"]
}

variable "enable_craft" {
  type        = bool
  description = "Create the sandbox node group (label onyx.app/workload=sandbox, taint workload=sandbox:NoSchedule, IMDSv2 hop limit 1). Chat sandbox tools run their sandboxes there. Set false for no sandbox nodes."
  default     = true

  validation {
    condition     = !var.enable_craft || !contains(keys(var.eks_managed_node_groups), "sandbox")
    error_message = "enable_craft injects a node group under the key \"sandbox\", which eks_managed_node_groups already defines. Rename your group so the Craft group does not replace it."
  }

  validation {
    condition     = !var.enable_craft || !var.enable_craft_pod_sandbox_node_group || !contains(keys(var.eks_managed_node_groups), "sandbox_pod")
    error_message = "enable_craft_pod_sandbox_node_group injects a node group under the key \"sandbox_pod\", which eks_managed_node_groups already defines. Rename your group."
  }
}

variable "craft_sandbox_node_instance_types" {
  type        = list(string)
  description = "Instance types for the sandbox node group."
  default     = ["m8i.2xlarge"]
}

variable "craft_sandbox_node_min_size" {
  type        = number
  description = "Min size of the sandbox node group."
  default     = 1
}

variable "craft_sandbox_node_max_size" {
  type        = number
  description = "Max size of the sandbox node group (cluster-autoscaler scales between min and max)."
  default     = 7
}

variable "craft_sandbox_node_desired_size" {
  type        = number
  description = "Desired size of the sandbox node group."
  default     = 1
}

variable "craft_sandbox_node_disk_size_gb" {
  type        = number
  description = "Root EBS volume (GiB) for sandbox nodes. Size so ephemeral-storage is NOT the binding scheduling dimension: each sandbox pod reserves ~5.5Gi eph, so allow (max_sandboxes_per_node * 5.5Gi) + system/image headroom. The AMI default (~20Gi) caps a node at ~3 sandboxes despite ~7 by CPU."
  default     = 200

  validation {
    condition     = var.craft_sandbox_node_disk_size_gb >= 20
    error_message = "craft_sandbox_node_disk_size_gb must be at least 20 GiB; the AL2023 AMI and OS overlay consume ~8 GiB, leaving too little ephemeral storage for even one sandbox pod (5Gi request) below that threshold."
  }
}

variable "craft_sandbox_node_disk_iops" {
  type        = number
  description = "Provisioned IOPS for the gp3 root volume of sandbox nodes. Null uses 6000 (the tested value) with the Firecracker runtime and 3000 with the pod runtime, because Firecracker sandboxes do much more disk I/O than pods."
  default     = null

  validation {
    condition     = var.craft_sandbox_node_disk_iops == null || (var.craft_sandbox_node_disk_iops >= 3000 && var.craft_sandbox_node_disk_iops <= 80000)
    error_message = "craft_sandbox_node_disk_iops must be between 3000 and 80000 (the gp3 range)."
  }
}

variable "craft_sandbox_node_disk_throughput" {
  type        = number
  description = "Provisioned throughput (MiB/s) for the gp3 root volume of sandbox nodes. Null uses 500 (the tested value) with the Firecracker runtime and 125 with the pod runtime."
  default     = null

  validation {
    condition     = var.craft_sandbox_node_disk_throughput == null || (var.craft_sandbox_node_disk_throughput >= 125 && var.craft_sandbox_node_disk_throughput <= 2000)
    error_message = "craft_sandbox_node_disk_throughput must be between 125 and 2000 MiB/s (the gp3 range)."
  }

  # gp3 allows at most 0.25 MiB/s of throughput per provisioned IOPS.
  validation {
    condition     = var.craft_sandbox_node_disk_throughput == null || var.craft_sandbox_node_disk_iops == null || var.craft_sandbox_node_disk_throughput <= var.craft_sandbox_node_disk_iops * 0.25
    error_message = "craft_sandbox_node_disk_throughput can be at most craft_sandbox_node_disk_iops * 0.25 (gp3 limit). Raise craft_sandbox_node_disk_iops."
  }
}

variable "craft_sandbox_runtime" {
  type        = string
  description = "How sandboxes run on the sandbox node group. \"firecracker\" labels and taints the group onyx.app/kvm=true (only the host agent and preflight tolerate the taint) and, on non-metal types, turns on nested virtualization so nodes expose /dev/kvm. It needs Intel c8i, m8i or r8i (or -flex) types, or Intel .metal types. \"pod\" is one container per sandbox. \"auto\" (default) picks \"firecracker\" when every craft_sandbox_node_instance_types entry supports it, else \"pod\"."
  default     = "auto"

  validation {
    condition     = contains(["auto", "pod", "firecracker"], var.craft_sandbox_runtime)
    error_message = "craft_sandbox_runtime must be \"auto\", \"pod\" or \"firecracker\"."
  }

  # EC2 nested virtualization exists on Intel 8th-generation types only. m7i
  # cannot use it, and Graviton (g) and AMD (a) types have no VMX at all.
  # Intel .metal types expose /dev/kvm without it.
  validation {
    condition = var.craft_sandbox_runtime != "firecracker" || alltrue([
      for t in var.craft_sandbox_node_instance_types :
      can(regex("^(c8i|m8i|r8i)(-flex)?\\.[0-9]*x?large$", t)) ||
      # Intel .metal: no "a" (AMD) or "g" (Graviton) in the family suffix.
      # a1 is Graviton and mac types cannot join EKS.
      (can(regex("^[a-z]+[0-9]+[b-fh-z]*\\.metal(-[0-9]+xl)?$", t)) && !startswith(t, "a1.") && !startswith(t, "mac"))
    ])
    error_message = "craft_sandbox_runtime = \"firecracker\" needs Intel c8i, m8i or r8i (or -flex) types for nested virtualization, or Intel .metal types, such as m8i.2xlarge or m7i.metal-24xl. Graviton (g), AMD (a) and older Intel types have no /dev/kvm; keep craft_sandbox_runtime = \"pod\" on them."
  }

  # The nested virtualization flag is set on the launch template, so it covers
  # every type in the group. Do not mix metal and nested types.
  validation {
    condition = var.craft_sandbox_runtime != "firecracker" || length(distinct([
      for t in var.craft_sandbox_node_instance_types : strcontains(t, ".metal")
    ])) == 1
    error_message = "craft_sandbox_node_instance_types must be all .metal types or all nested virtualization types when craft_sandbox_runtime = \"firecracker\"."
  }
}

variable "enable_craft_pod_sandbox_node_group" {
  type        = bool
  description = "With the Firecracker runtime, also create a small pod sandbox node group (label onyx.app/workload=sandbox, taint workload=sandbox, no onyx.app/kvm). Pod sandboxes run there, because the Firecracker nodes carry the onyx.app/kvm taint. Ignored when craft_sandbox_runtime = \"auto\" picks \"pod\"."
  default     = false

  validation {
    condition     = !var.enable_craft_pod_sandbox_node_group || var.craft_sandbox_runtime != "pod"
    error_message = "enable_craft_pod_sandbox_node_group needs the Firecracker runtime. With the pod runtime, the sandbox node group already runs pod sandboxes."
  }
}

variable "craft_pod_sandbox_node_instance_types" {
  type        = list(string)
  description = "Instance types for the pod sandbox node group next to a Firecracker group. One pod sandbox requests about 1.1 vCPU, 2.3 GiB and 5.5 GiB of ephemeral storage."
  default     = ["m8i.xlarge"]
}

variable "craft_pod_sandbox_node_min_size" {
  type        = number
  description = "Min size of the pod sandbox node group next to a Firecracker group."
  default     = 1
}

variable "craft_pod_sandbox_node_max_size" {
  type        = number
  description = "Max size of the pod sandbox node group next to a Firecracker group (cluster-autoscaler scales between min and max)."
  default     = 2
}

variable "craft_pod_sandbox_node_desired_size" {
  type        = number
  description = "Desired size of the pod sandbox node group next to a Firecracker group."
  default     = 1
}

variable "eks_managed_node_groups" {
  type        = map(any)
  description = "EKS managed node groups with EBS volume configuration"
  default = {
    # Main node group for all pods except the in-cluster document index
    main = {
      name           = "main-node-group"
      instance_types = null # Will be set from var.main_node_instance_types
      min_size       = 1
      max_size       = 5
      # EBS volume configuration
      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = 100
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
            iops                  = 3000
            throughput            = 125
          }
        }
      }
      # No taints for main node group
      taints = []
    }
    # Dedicated document-index (OpenSearch) node group. The key, name, and taint
    # keep their legacy `vespa` names so existing node groups are not replaced.
    vespa = {
      name           = "vespa-node-group"
      instance_types = null # Will be set from var.vespa_node_instance_types
      min_size       = 1
      max_size       = 1
      # Larger EBS volume for document index storage
      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = 100
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
            iops                  = 3000
            throughput            = 125
          }
        }
      }
      # Taint to ensure only document index pods can schedule here
      taints = [
        {
          key    = "vespa-dedicated"
          value  = "true"
          effect = "NO_SCHEDULE"
        }
      ]
    }
  }
}

variable "tags" {
  type        = map(string)
  description = "Tags to apply to the resources"
  default     = {}
}

variable "create_gp3_storage_class" {
  type        = bool
  description = "Whether to create the gp3 storage class. The gp3 storage class will be patched to make it default and allow volume expansion."
  default     = true
}

variable "s3_bucket_names" {
  type        = list(string)
  description = "List of S3 bucket names that workloads in this cluster are allowed to access via IRSA. If empty, no S3 access role/policy/service account will be created."
  default     = []
}

variable "irsa_service_account_namespace" {
  type        = string
  description = "Namespace for IRSA-enabled Kubernetes service accounts (used by S3 and RDS)"
  default     = "onyx"
}

variable "irsa_service_account_name" {
  type        = string
  description = "Name of the IRSA-enabled Kubernetes service account for workload access (S3 + optional RDS)"
  default     = "onyx-workload-access"
}

variable "irsa_additional_service_account_names" {
  type        = list(string)
  description = "Additional service accounts in irsa_service_account_namespace that may assume the workload IRSA role. Use this for chart-created workloads, such as <release>-sandbox-proxy, that also need RDS IAM auth. The role is created when s3_bucket_names is non-empty or RDS IAM auth is enabled."
  default     = []
}

variable "enable_rds_iam_for_service_account" {
  type        = bool
  description = "Whether to create a dedicated RDS IRSA role and service account (grants rds-db:connect)"
  default     = false
}

variable "rds_db_username" {
  type        = string
  description = "Database username to allow via rds-db:connect"
  default     = null
}

variable "rds_db_connect_arn" {
  type        = string
  description = "Full rds-db:connect ARN to allow (required when enable_rds_iam_for_service_account is true)"
  default     = null
}

variable "cluster_enabled_log_types" {
  type        = list(string)
  description = "EKS control plane log types to enable (valid: api, audit, authenticator, controllerManager, scheduler)"
  default     = ["api", "audit", "authenticator", "controllerManager", "scheduler"]

  validation {
    condition     = alltrue([for t in var.cluster_enabled_log_types : contains(["api", "audit", "authenticator", "controllerManager", "scheduler"], t)])
    error_message = "Each entry must be one of: api, audit, authenticator, controllerManager, scheduler."
  }
}

variable "cloudwatch_log_group_retention_in_days" {
  type        = number
  description = "Number of days to retain EKS control plane logs in CloudWatch (0 = never expire). Default 400 = 12 months + 30-day buffer for the common twelve-month log-retention control."
  default     = 400

  validation {
    condition     = contains([0, 1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.cloudwatch_log_group_retention_in_days)
    error_message = "Must be a valid CloudWatch retention value (0, 1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653)."
  }
}

variable "enable_network_policy" {
  type        = bool
  description = "Adopt the VPC CNI addon and turn on NetworkPolicy enforcement. Updates use resolve_conflicts_on_update = PRESERVE so out-of-band aws-node settings survive; the trade-off is that a cluster whose addon already sets enableNetworkPolicy=false explicitly keeps that value, and enforcement stays off. Check the addon's configuration_values after the first apply."
  default     = false
}

variable "manage_core_addons" {
  type        = bool
  description = "New clusters only. Install vpc-cni (before the node groups, with NetworkPolicy enforcement on), kube-proxy and CoreDNS as EKS addons. The upstream EKS module v21 creates no default addons, so without them the nodes of a new cluster never become Ready. Keep false on a cluster that already runs these components. Cannot be combined with enable_network_policy: on a cluster that already has it, the CNI addon would move to another resource and be replaced."
  default     = false

  validation {
    condition     = !(var.manage_core_addons && var.enable_network_policy)
    error_message = "Set only one of manage_core_addons and enable_network_policy. manage_core_addons (new clusters) already turns on NetworkPolicy enforcement. On an existing cluster with enable_network_policy = true, keep manage_core_addons = false: switching moves the vpc-cni addon to another resource, and Terraform would replace the running CNI."
  }
}

variable "vpc_cni_addon_version" {
  type        = string
  description = "VPC CNI addon version to pin when enable_network_policy or manage_core_addons is true. Set to the cluster's currently-running version (set CLUSTER_NAME, then: aws eks describe-addon --cluster-name \"$CLUSTER_NAME\" --addon-name vpc-cni --query 'addon.addonVersion') to avoid an unintended CNI upgrade on adoption."
  default     = "v1.20.4-eksbuild.2"
}

variable "iam_role_permissions_boundary" {
  type        = string
  description = "ARN of a permissions boundary to attach to every IAM role this module creates. Null attaches none. Needed when the caller may only create bounded roles."
  default     = null
}

variable "iam_role_path" {
  type        = string
  description = "IAM path for every role this module creates. Null keeps the default path (/). Changing it on an existing stack replaces the roles."
  default     = null
}

variable "cluster_admin_principal_arn" {
  type        = string
  description = "IAM principal that gets cluster-admin (EKS access entry) and administers the cluster's KMS key. Null keeps the upstream default: whoever runs Terraform, which changes both when a different principal applies. For an SSO role, use the full path ARN (arn:aws:iam::<account>:role/aws-reserved/sso.amazonaws.com/<region>/AWSReservedSSO_...)."
  default     = null
}

variable "node_imds_hop_limit" {
  type        = number
  description = "IMDSv2 PUT response hop limit on the main, document-index and GPU node groups, and on any node group in eks_managed_node_groups that does not set its own metadata_options. 1 stops pods on the pod network from reaching the node IAM role; 2 lets them. Node groups that use the module metadata_options also require IMDSv2 tokens. A change replaces the nodes of each group, as the group's update policy allows."
  default     = 1

  validation {
    condition     = contains([1, 2], var.node_imds_hop_limit)
    error_message = "node_imds_hop_limit must be 1 or 2."
  }
}
