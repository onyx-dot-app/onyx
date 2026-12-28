# The sandbox node group's map key was `craft_sandbox`; it is now
# `sandbox`. The key is part of the upstream module's instance address, so
# without this the group is destroyed and recreated, evicting its workloads.
moved {
  from = module.eks.module.eks_managed_node_group["craft_sandbox"]
  to   = module.eks.module.eks_managed_node_group["sandbox"]
}

# Upstream v21 dropped enable_security_groups_for_pods (default true in v20),
# so the cluster role keeps this policy through iam_role_additional_policies.
moved {
  from = module.eks.aws_iam_role_policy_attachment.this["AmazonEKSVPCResourceController"]
  to   = module.eks.aws_iam_role_policy_attachment.additional["AmazonEKSVPCResourceController"]
}

locals {
  # Pin to the cluster's running CNI so adoption only flips enableNetworkPolicy.
  # PRESERVE keeps out-of-band aws-node settings; OVERWRITE on create is
  # required to adopt the previously-unmanaged addon (PRESERVE isn't valid there).
  vpc_cni_addon = {
    addon_version               = var.vpc_cni_addon_version
    most_recent                 = false
    resolve_conflicts_on_create = "OVERWRITE"
    resolve_conflicts_on_update = "PRESERVE"
    configuration_values = jsonencode({
      enableNetworkPolicy = "true"
    })
  }

  # Upstream v21 creates a cluster without the default vpc-cni, kube-proxy and
  # CoreDNS. manage_core_addons (new clusters) installs them as EKS addons, the
  # CNI before the node groups and with NetworkPolicy enforcement on.
  # enable_network_policy (existing clusters) adopts only the CNI, after the
  # node groups. Upstream keeps the two CNI placements in different resources,
  # so the flags are exclusive: switching would replace the running CNI.
  cluster_addons = merge(
    var.enable_network_policy ? {
      vpc-cni = local.vpc_cni_addon
    } : {},
    var.manage_core_addons ? {
      vpc-cni    = merge(local.vpc_cni_addon, { before_compute = true })
      kube-proxy = { resolve_conflicts_on_create = "OVERWRITE" }
      coredns    = { resolve_conflicts_on_create = "OVERWRITE" }
    } : {},
  )

  # Upstream v21 changed these node group defaults. Pin the v20 values so the
  # upgrade does not roll nodes, change AMIs or resize groups. The IMDS hop limit
  # is var.node_imds_hop_limit, not the v20 value of 2. A node group can still
  # override any of them.
  node_group_defaults = merge(
    {
      ami_type                       = "AL2023_x86_64_STANDARD"
      enable_monitoring              = true
      use_latest_ami_release_version = false
      enable_efa_only                = false
      metadata_options = {
        http_endpoint               = "enabled"
        http_tokens                 = "required"
        http_put_response_hop_limit = var.node_imds_hop_limit
      }
    },
    local.node_group_iam_role_settings,
  )

  s3_bucket_arns = [for name in var.s3_bucket_names : {
    bucket_arn     = "arn:aws:s3:::${name}"
    bucket_objects = "arn:aws:s3:::${name}/*"
  }]

  workload_irsa_enabled = (
    length(var.s3_bucket_names) > 0 ||
    (var.enable_rds_iam_for_service_account && var.rds_db_connect_arn != null)
  )

  # Settings for every IAM role the upstream modules create. Only keys that are
  # set, so leaving both inputs unset renders exactly the previous config.
  node_group_iam_role_settings = {
    for k, v in {
      iam_role_permissions_boundary = var.iam_role_permissions_boundary
      iam_role_path                 = var.iam_role_path
    } : k => v if v != null
  }
  addon_iam_role_settings = {
    for k, v in {
      role_permissions_boundary_arn = var.iam_role_permissions_boundary
      role_path                     = var.iam_role_path
    } : k => v if v != null
  }

  # The module's default chart 1.7.1 (controller v2.7.1) strips the native preStop
  # sleep the onyx chart sets, so api and web pods fail admission once the namespace
  # has the readiness-gate label. Its bundled IAM policy predates the actions below,
  # scoped as in the controller's docs/install/iam_policy.json.
  # vpcId and region are set so the controller does not read them from IMDS,
  # which pods cannot reach when the node hop limit is 1.
  aws_load_balancer_controller_settings = merge(local.addon_iam_role_settings, {
    chart_version = "3.6.2"
    set = [
      { name = "vpcId", value = var.vpc_id },
      { name = "region", value = data.aws_region.current.region },
    ]
    policy_statements = [
      {
        sid = "ControllerDescribeSinceModulePolicy"
        actions = [
          "ec2:DescribeIpamPools",
          "ec2:DescribeRouteTables",
          "ec2:GetSecurityGroupsForVpc",
          "elasticloadbalancing:DescribeCapacityReservation",
          "elasticloadbalancing:DescribeListenerAttributes",
        ]
        resources = ["*"]
      },
      {
        sid = "ControllerModifyOwnedSinceModulePolicy"
        actions = [
          "elasticloadbalancing:ModifyCapacityReservation",
          "elasticloadbalancing:ModifyIpPools",
          "elasticloadbalancing:ModifyListenerAttributes",
        ]
        resources = ["*"]
        conditions = [
          {
            test     = "Null"
            variable = "aws:ResourceTag/elbv2.k8s.aws/cluster"
            values   = ["false"]
          },
        ]
      },
      {
        sid       = "ControllerListenerRulesSinceModulePolicy"
        actions   = ["elasticloadbalancing:SetRulePriorities"]
        resources = ["*"]
      },
    ]
  })

  workload_irsa_service_account_subjects = [
    for service_account_name in distinct(concat(
      [var.irsa_service_account_name],
      var.irsa_additional_service_account_names,
    )) :
    "system:serviceaccount:${var.irsa_service_account_namespace}:${service_account_name}"
  ]

  # Optional dedicated GPU node group for the embedding model server.
  # Tainted so ONLY pods that tolerate nvidia.com/gpu (the model pod) land here,
  # and uses the EKS NVIDIA accelerated AMI which ships the GPU driver + runtime.
  gpu_node_groups = var.enable_gpu_node ? {
    gpu = {
      name           = "gpu-node-group"
      instance_types = var.gpu_node_instance_types
      ami_type       = "AL2023_x86_64_NVIDIA"
      min_size       = 1
      max_size       = 1
      labels = {
        "onyx.app/gpu" = "true"
      }
      taints = [
        {
          key    = "nvidia.com/gpu"
          value  = "true"
          effect = "NO_SCHEDULE"
        }
      ]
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
    }
  } : {}

  # Keep these patterns in sync with the craft_sandbox_runtime validations.
  craft_sandbox_nested_types = alltrue([
    for t in var.craft_sandbox_node_instance_types :
    can(regex("^(c8i|m8i|r8i)(-flex)?\\.[0-9]*x?large$", t))
  ])
  craft_sandbox_metal_types = alltrue([
    for t in var.craft_sandbox_node_instance_types :
    can(regex("^[a-z]+[0-9]+[b-fh-z]*\\.metal(-[0-9]+xl)?$", t)) && !startswith(t, "a1.") && !startswith(t, "mac")
  ])
  craft_sandbox_kvm_capable = length(var.craft_sandbox_node_instance_types) > 0 && (local.craft_sandbox_nested_types || local.craft_sandbox_metal_types)
  craft_sandbox_runtime = (
    var.craft_sandbox_runtime != "auto" ? var.craft_sandbox_runtime :
    local.craft_sandbox_kvm_capable ? "firecracker" : "pod"
  )
  craft_sandbox_firecracker     = local.craft_sandbox_runtime == "firecracker"
  craft_sandbox_disk_iops       = coalesce(var.craft_sandbox_node_disk_iops, local.craft_sandbox_firecracker ? 6000 : 3000)
  craft_sandbox_disk_throughput = coalesce(var.craft_sandbox_node_disk_throughput, local.craft_sandbox_firecracker ? 500 : 125)
  # "auto" picks Firecracker once a node from the KVM group registers, and
  # hides chat sandbox tools until then.
  sandbox_helm_values = yamlencode({
    craft = {
      sandboxRuntime = var.enable_craft && local.craft_sandbox_runtime == "pod" ? "pod" : "auto"
    }
  })
  craft_firecracker_max_map_count = 1048576
  craft_firecracker_sysctl_script = <<-EOT
    #!/bin/bash
    set -euo pipefail
    echo "vm.max_map_count = ${local.craft_firecracker_max_map_count}" > /etc/sysctl.d/99-onyx-firecracker.conf
    sysctl -w vm.max_map_count=${local.craft_firecracker_max_map_count}
  EOT
  craft_sandbox_metal = alltrue([
    for t in var.craft_sandbox_node_instance_types : strcontains(t, ".metal")
  ])

  craft_sandbox_workload_taint = {
    key    = "workload"
    value  = "sandbox"
    effect = "NO_SCHEDULE"
  }
  craft_sandbox_metadata_options = {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  # cluster-autoscaler auto-discovery: tag the node group's ASG so demand
  # beyond min_size adds nodes (and scales back down when idle).
  craft_sandbox_autoscaler_tags = {
    "k8s.io/cluster-autoscaler/enabled"             = "true"
    "k8s.io/cluster-autoscaler/${var.cluster_name}" = "owned"
  }

  # Optional dedicated sandbox node group. Sandbox pods pin here
  # via nodeSelector onyx.app/workload=sandbox + toleration of the workload taint.
  # IMDSv2 hop-limit 1 blocks sandboxed containers from the node metadata service.
  # The root disk is sized via craft_sandbox_node_disk_size_gb so ephemeral-storage
  # stops being the binding scheduling dimension (each sandbox pod reserves ~5.5Gi
  # eph; the AMI default ~20Gi caps a node at ~3 sandboxes vs ~7 by CPU).
  craft_sandbox_node_groups = var.enable_craft ? {
    sandbox = merge({
      name           = "sandbox-node-group"
      instance_types = var.craft_sandbox_node_instance_types
      min_size       = var.craft_sandbox_node_min_size
      max_size       = var.craft_sandbox_node_max_size
      desired_size   = var.craft_sandbox_node_desired_size
      labels = merge(
        { "onyx.app/workload" = "sandbox" },
        local.craft_sandbox_firecracker ? { "onyx.app/kvm" = "true" } : {},
      )
      # Kubelet does not count microVM memory, so a Firecracker node also
      # carries the onyx.app/kvm taint. Only the host agent and preflight
      # tolerate it; pod sandboxes stay off.
      taints = concat(
        [local.craft_sandbox_workload_taint],
        local.craft_sandbox_firecracker ? [{
          key    = "onyx.app/kvm"
          value  = "true"
          effect = "NO_SCHEDULE"
        }] : [],
      )
      metadata_options = local.craft_sandbox_metadata_options
      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = var.craft_sandbox_node_disk_size_gb
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
            iops                  = local.craft_sandbox_disk_iops
            throughput            = local.craft_sandbox_disk_throughput
          }
        }
      }
      tags = local.craft_sandbox_autoscaler_tags
      },
      # Firecracker needs /dev/kvm. Non-metal Intel types get it from nested
      # virtualization on the launch template. A spot reclaim kills every
      # microVM on the node, so the group stays on-demand.
      local.craft_sandbox_firecracker ? { capacity_type = "ON_DEMAND" } : {},
      local.craft_sandbox_firecracker ? {
        # AL2023 ships vm.max_map_count 524288; the Firecracker host agent
        # preflight needs 1048576.
        cloudinit_pre_nodeadm = [{
          content_type = "text/x-shellscript"
          content      = local.craft_firecracker_sysctl_script
        }]
      } : {},
      local.craft_sandbox_firecracker && !local.craft_sandbox_metal ? {
        cpu_options = { nested_virtualization = "enabled" }
      } : {},
    )
  } : {}

  # Optional pod sandbox group beside a Firecracker group. It has the same
  # label and taint as a pod-runtime sandbox group but no onyx.app/kvm, so pod
  # sandboxes land here and not on the KVM nodes.
  craft_pod_sandbox_node_groups = var.enable_craft && local.craft_sandbox_firecracker && var.enable_craft_pod_sandbox_node_group ? {
    sandbox_pod = {
      name             = "sandbox-pod-group"
      instance_types   = var.craft_pod_sandbox_node_instance_types
      min_size         = var.craft_pod_sandbox_node_min_size
      max_size         = var.craft_pod_sandbox_node_max_size
      desired_size     = var.craft_pod_sandbox_node_desired_size
      labels           = { "onyx.app/workload" = "sandbox" }
      taints           = [local.craft_sandbox_workload_taint]
      metadata_options = local.craft_sandbox_metadata_options
      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = var.craft_sandbox_node_disk_size_gb
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
            iops                  = 3000
            throughput            = 125
          }
        }
      }
      tags = local.craft_sandbox_autoscaler_tags
    }
  } : {}

  # Every node group, with node_group_defaults under it.
  eks_managed_node_groups = {
    for k, v in merge(var.eks_managed_node_groups, local.gpu_node_groups, local.craft_sandbox_node_groups, local.craft_pod_sandbox_node_groups) : k => merge(local.node_group_defaults, v,
      {
        instance_types = v.instance_types != null ? v.instance_types : (
          k == "main" ? var.main_node_instance_types :
          k == "vespa" ? var.vespa_node_instance_types :
          v.instance_types
        )
        # Upstream v21 takes taints as a map. Accept the list form too.
        taints = try({ for i, t in tolist(v.taints) : tostring(i) => t }, v.taints, null)
      },
      # Only add subnet_ids override for the document-index node group if specified
      k == "vespa" && length(var.vespa_node_subnet_ids) > 0 ? {
        subnet_ids = var.vespa_node_subnet_ids
      } : {},
      # Only add subnet_ids override for main node group if specified
      k == "main" && length(var.main_node_subnet_ids) > 0 ? {
        subnet_ids = var.main_node_subnet_ids
      } : {},
      # Override main node group scaling bounds (defaults preserve prior behavior).
      # Raising min_size forces the cluster-autoscaler to keep an always-on
      # baseline. desired_size must be >= min_size or the EKS API rejects the
      # node group at creation (the upstream module defaults desired to 1 and
      # ignores changes to it after create).
      k == "main" ? {
        min_size     = coalesce(var.main_node_min_size, v.min_size)
        max_size     = coalesce(var.main_node_max_size, v.max_size)
        desired_size = try(v.desired_size, coalesce(var.main_node_min_size, v.min_size))
      } : {},
      # Disk override for the document-index node; null keeps the map
      # default. Merge preserves any other device mappings on the group.
      k == "vespa" && var.vespa_node_disk_size_gb != null ? {
        block_device_mappings = merge(try(v.block_device_mappings, {}), {
          xvda = {
            device_name = "/dev/xvda"
            ebs = merge(
              try(v.block_device_mappings.xvda.ebs, {}),
              { volume_size = var.vespa_node_disk_size_gb }
            )
          }
        })
      } : {}
    ) if k != "vespa" || var.vespa_node_enabled
  }
}

# The variable validation skips this when either value is null (resolved per runtime).
resource "terraform_data" "craft_sandbox_disk_check" {
  count = var.enable_craft ? 1 : 0

  lifecycle {
    precondition {
      condition     = local.craft_sandbox_disk_throughput <= local.craft_sandbox_disk_iops * 0.25
      error_message = "The sandbox node disk throughput (${local.craft_sandbox_disk_throughput} MiB/s) can be at most its IOPS (${local.craft_sandbox_disk_iops}) * 0.25 (gp3 limit). Set craft_sandbox_node_disk_iops higher or craft_sandbox_node_disk_throughput lower."
    }
  }
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.23"

  name               = var.cluster_name
  kubernetes_version = var.cluster_version

  vpc_id                       = var.vpc_id
  subnet_ids                   = var.subnet_ids
  endpoint_public_access       = var.public_cluster_enabled
  endpoint_private_access      = var.private_cluster_enabled
  endpoint_public_access_cidrs = var.cluster_endpoint_public_access_cidrs
  # By default the cluster-admin access entry and the KMS key administrator
  # are whoever runs Terraform, so an apply by a different principal moves
  # them. cluster_admin_principal_arn pins both. It reuses the module's own
  # cluster_creator / admin keys, so pinning the current principal plans no
  # change.
  enable_cluster_creator_admin_permissions = var.cluster_admin_principal_arn == null
  access_entries = var.cluster_admin_principal_arn == null ? {} : {
    cluster_creator = {
      principal_arn = var.cluster_admin_principal_arn
      type          = "STANDARD"
      policy_associations = {
        admin = {
          policy_arn = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = {
            type = "cluster"
          }
        }
      }
    }
  }
  kms_key_administrators = var.cluster_admin_principal_arn == null ? [] : [var.cluster_admin_principal_arn]

  iam_role_permissions_boundary = var.iam_role_permissions_boundary
  iam_role_path                 = var.iam_role_path
  iam_role_additional_policies = {
    AmazonEKSVPCResourceController = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonEKSVPCResourceController"
  }

  # Control plane logging
  enabled_log_types                      = var.cluster_enabled_log_types
  cloudwatch_log_group_retention_in_days = var.cloudwatch_log_group_retention_in_days

  addons = local.cluster_addons

  eks_managed_node_groups = local.eks_managed_node_groups

  tags = var.tags
}

# NVIDIA device plugin: advertises nvidia.com/gpu on the GPU nodes so the
# embedding model pod can request it. Tolerates the GPU taint and only runs on
# nodes labeled onyx.app/gpu=true. Only created when the GPU node group exists.
resource "helm_release" "nvidia_device_plugin" {
  count = var.enable_gpu_node ? 1 : 0

  name       = "nvidia-device-plugin"
  repository = "https://nvidia.github.io/k8s-device-plugin"
  chart      = "nvidia-device-plugin"
  version    = "0.17.1"
  namespace  = "kube-system"

  # Null out the chart's default Node Feature Discovery affinity (we don't run
  # NFD, so its pci-10de / nvidia.com/gpu.present requirements exclude our node).
  # null (not {}) is required to actually override the chart default. Pin the
  # plugin to our labeled, tainted GPU node via nodeSelector + toleration.
  values = [<<-YAML
    affinity: null
    nodeSelector:
      onyx.app/gpu: "true"
    tolerations:
      - key: nvidia.com/gpu
        operator: Exists
        effect: NoSchedule
  YAML
  ]

  depends_on = [module.eks]
}

# https://aws.amazon.com/blogs/containers/amazon-ebs-csi-driver-is-now-generally-available-in-amazon-eks-add-ons/
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_iam_policy" "ebs_csi_policy" {
  arn = "arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"
}

module "irsa-ebs-csi" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-assumable-role-with-oidc"
  version = "4.7.0"

  create_role                   = true
  role_name                     = "AmazonEKSTFEBSCSIRole-${module.eks.cluster_name}"
  role_path                     = coalesce(var.iam_role_path, "/")
  role_permissions_boundary_arn = var.iam_role_permissions_boundary != null ? var.iam_role_permissions_boundary : ""
  provider_url                  = module.eks.oidc_provider
  role_policy_arns              = [data.aws_iam_policy.ebs_csi_policy.arn]
  oidc_fully_qualified_subjects = ["system:serviceaccount:kube-system:ebs-csi-controller-sa"]

  depends_on = [module.eks]
}

# Create the EBS CSI Driver addon for volume provisioning.
resource "aws_eks_addon" "ebs-csi" {
  cluster_name             = module.eks.cluster_name
  addon_name               = "aws-ebs-csi-driver"
  service_account_role_arn = module.irsa-ebs-csi.iam_role_arn
  tags                     = var.tags

  depends_on = [module.eks]
}

# Create GP3 storage class for EBS volumes
resource "kubernetes_storage_class" "gp3_default" {
  count = var.create_gp3_storage_class ? 1 : 0
  metadata {
    name = "gp3"
    annotations = {
      "storageclass.kubernetes.io/is-default-class" = "true"
    }
  }

  storage_provisioner    = "ebs.csi.aws.com"
  reclaim_policy         = "Delete"
  volume_binding_mode    = "WaitForFirstConsumer"
  allow_volume_expansion = true

  parameters = {
    type = "gp3"
  }

  depends_on = [aws_eks_addon.ebs-csi]
}

# Create some important addons for the EKS cluster.
module "eks_blueprints_addons" {
  source  = "aws-ia/eks-blueprints-addons/aws"
  version = "1.16.3"

  cluster_name      = module.eks.cluster_name
  cluster_endpoint  = module.eks.cluster_endpoint
  cluster_version   = module.eks.cluster_version
  oidc_provider_arn = module.eks.oidc_provider_arn

  enable_aws_load_balancer_controller = true
  enable_karpenter                    = false
  enable_metrics_server               = true
  enable_cluster_autoscaler           = true

  # The two add-ons above that create IRSA roles.
  aws_load_balancer_controller = local.aws_load_balancer_controller_settings
  cluster_autoscaler           = local.addon_iam_role_settings

  depends_on = [module.eks]
}

# Supplementary RBAC for the cluster-autoscaler: its chart's hardcoded
# ClusterRole covers storageclasses/csinodes/csidrivers but NOT
# volumeattachments (and exposes no values hook to extend it), so EBS-AZ-aware
# scale-up fails with "cannot list volumeattachments" — a pod pending on an
# AZ-locked volume never triggers a node in that AZ. NOTE: if these objects
# were already created by hand on the cluster, import them before the first
# apply:
#   terraform import '...kubernetes_cluster_role.cluster_autoscaler_volumeattachments' onyx-cluster-autoscaler-volumeattachments
#   terraform import '...kubernetes_cluster_role_binding.cluster_autoscaler_volumeattachments' onyx-cluster-autoscaler-volumeattachments
resource "kubernetes_cluster_role" "cluster_autoscaler_volumeattachments" {
  metadata {
    name   = "onyx-cluster-autoscaler-volumeattachments"
    labels = { "app.kubernetes.io/managed-by" = "terraform" }
  }

  rule {
    api_groups = ["storage.k8s.io"]
    resources  = ["volumeattachments"]
    verbs      = ["list", "watch", "get"]
  }

  depends_on = [module.eks_blueprints_addons]
}

resource "kubernetes_cluster_role_binding" "cluster_autoscaler_volumeattachments" {
  metadata {
    name   = "onyx-cluster-autoscaler-volumeattachments"
    labels = { "app.kubernetes.io/managed-by" = "terraform" }
  }

  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "ClusterRole"
    name      = kubernetes_cluster_role.cluster_autoscaler_volumeattachments.metadata[0].name
  }

  subject {
    kind      = "ServiceAccount"
    name      = "cluster-autoscaler-sa"
    namespace = "kube-system"
  }

  depends_on = [module.eks_blueprints_addons]
}

# Create IAM policy for S3 access (optional)
resource "aws_iam_policy" "s3_access_policy" {
  count       = length(var.s3_bucket_names) == 0 ? 0 : 1
  name        = "${module.eks.cluster_name}-s3-access-policy"
  description = "Policy for S3 access from EKS cluster"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:ListBucket"
        ]
        Resource = flatten([
          for a in local.s3_bucket_arns : [a.bucket_arn, a.bucket_objects]
        ])
      }
    ]
  })
}

# Create IAM role for workload access using IRSA (S3 + RDS)
module "irsa-workload-access" {
  count   = local.workload_irsa_enabled ? 1 : 0
  source  = "terraform-aws-modules/iam/aws//modules/iam-assumable-role-with-oidc"
  version = "4.7.0"

  create_role                   = true
  role_name                     = "AmazonEKSTFWorkloadAccessRole-${module.eks.cluster_name}"
  role_path                     = coalesce(var.iam_role_path, "/")
  role_permissions_boundary_arn = var.iam_role_permissions_boundary != null ? var.iam_role_permissions_boundary : ""
  provider_url                  = module.eks.oidc_provider
  role_policy_arns              = aws_iam_policy.s3_access_policy[*].arn
  oidc_fully_qualified_subjects = local.workload_irsa_service_account_subjects

  depends_on = [module.eks]
}

# Create Kubernetes service account for workload IRSA access (optional)
resource "kubernetes_service_account" "s3_access" {
  count = local.workload_irsa_enabled ? 1 : 0
  metadata {
    name      = var.irsa_service_account_name
    namespace = var.irsa_service_account_namespace
    annotations = {
      "eks.amazonaws.com/role-arn" = module.irsa-workload-access[0].iam_role_arn
    }
  }
}

# If RDS IAM auth is enabled, create a policy to allow the workload IRSA role to connect to RDS using IAM auth
resource "aws_iam_policy" "rds_iam_connect_policy" {
  count       = var.enable_rds_iam_for_service_account && var.rds_db_connect_arn != null ? 1 : 0
  name        = "${module.eks.cluster_name}-rds-iam-connect-policy"
  description = "Allow EKS service account to connect to RDS using IAM auth"

  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect = "Allow",
        Action = [
          "rds-db:connect"
        ],
        Resource = [
          var.rds_db_connect_arn
        ]
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "attach_rds_connect_to_workload_role" {
  count      = var.enable_rds_iam_for_service_account && var.rds_db_connect_arn != null ? 1 : 0
  role       = module.irsa-workload-access[0].iam_role_name
  policy_arn = aws_iam_policy.rds_iam_connect_policy[0].arn

  depends_on = [module.irsa-workload-access]
}
