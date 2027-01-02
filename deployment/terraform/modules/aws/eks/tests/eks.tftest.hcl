# Plans the module against mocked providers, so these run without an AWS
# account or a cluster. Run with `terraform test` from the module directory.

mock_provider "aws" {
  # The provider still validates ARNs and policy JSON, so random mock strings fail.
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
      arn        = "arn:aws:iam::123456789012:role/terraform"
    }
  }
  mock_data "aws_iam_session_context" {
    defaults = {
      issuer_arn = "arn:aws:iam::123456789012:role/terraform"
    }
  }
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
  mock_data "aws_iam_policy" {
    defaults = {
      arn = "arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"
    }
  }
  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }
  }
  mock_data "aws_region" {
    defaults = {
      region = "us-east-2"
      name   = "us-east-2"
    }
  }
}

mock_provider "helm" {}
mock_provider "kubernetes" {}
mock_provider "tls" {}
mock_provider "time" {}
mock_provider "cloudinit" {}
mock_provider "null" {}

variables {
  cluster_name = "onyx"
  vpc_id       = "vpc-0123456789abcdef0"
  subnet_ids   = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
}

run "defaults_plan" {
  command = plan

  assert {
    condition     = length(module.eks.cluster_addons) == 0
    error_message = "By default the module adds no EKS addons, so existing clusters plan no change."
  }

  assert {
    condition = (
      local.node_group_defaults.metadata_options.http_put_response_hop_limit == 1 &&
      local.node_group_defaults.metadata_options.http_tokens == "required"
    )
    error_message = "Node groups must default to IMDSv2 with hop limit 1, so pods cannot reach the node role."
  }

  assert {
    condition = alltrue([
      for k in ["main", "vespa"] :
      local.eks_managed_node_groups[k].metadata_options.http_put_response_hop_limit == 1
    ])
    error_message = "The main and document-index node groups must get the default hop limit of 1."
  }

  assert {
    condition = (
      { for s in local.aws_load_balancer_controller_settings.set : s.name => s.value } ==
      { vpcId = "vpc-0123456789abcdef0", region = "us-east-2" }
    )
    error_message = "The load balancer controller must get vpcId and region from Terraform, not from IMDS."
  }

  assert {
    condition     = local.node_group_defaults.enable_monitoring && !local.node_group_defaults.use_latest_ami_release_version
    error_message = "Node groups must keep v20 detailed monitoring and must not move to the latest AMI release."
  }

  assert {
    condition     = !local.node_group_defaults.enable_efa_only
    error_message = "Node groups must keep the v20 enable_efa_only default of false."
  }
}

run "imds_hop_limit_applies_to_every_default_node_group" {
  command = plan
  variables {
    node_imds_hop_limit = 2
    enable_gpu_node     = true
  }

  assert {
    condition = alltrue([
      for k in ["main", "vespa", "gpu"] :
      local.eks_managed_node_groups[k].metadata_options.http_put_response_hop_limit == 2
    ])
    error_message = "node_imds_hop_limit must set the hop limit of the node group defaults."
  }

  assert {
    condition     = local.eks_managed_node_groups["sandbox"].metadata_options.http_put_response_hop_limit == 1
    error_message = "Sandbox node groups must keep hop limit 1 whatever node_imds_hop_limit is."
  }
}

run "default_sandbox_group_is_firecracker" {
  command = plan

  assert {
    condition = (
      local.craft_sandbox_runtime == "firecracker" &&
      local.craft_sandbox_node_groups.sandbox.labels["onyx.app/kvm"] == "true" &&
      local.craft_sandbox_node_groups.sandbox.cpu_options.nested_virtualization == "enabled" &&
      local.craft_sandbox_node_groups.sandbox.capacity_type == "ON_DEMAND"
    )
    error_message = "By default the module must create a Firecracker sandbox group on the KVM-capable m8i.2xlarge type."
  }

  assert {
    condition = (
      local.craft_sandbox_node_groups.sandbox.block_device_mappings.xvda.ebs.iops == 6000 &&
      local.craft_sandbox_node_groups.sandbox.block_device_mappings.xvda.ebs.throughput == 500
    )
    error_message = "Firecracker sandbox disks default to the tested 6000 IOPS and 500 MiB/s."
  }

  assert {
    condition     = output.craft_sandbox_runtime == "firecracker" && yamldecode(output.sandbox_helm_values).craft.sandboxRuntime == "auto"
    error_message = "A Firecracker group must output craft.sandboxRuntime: auto, so the chart picks Firecracker from the registered nodes."
  }

  assert {
    condition     = length(local.craft_pod_sandbox_node_groups) == 0
    error_message = "The pod sandbox group stays off by default."
  }
}

run "auto_metal_is_firecracker" {
  command = plan
  variables {
    craft_sandbox_node_instance_types = ["m7i.metal-24xl"]
  }

  assert {
    condition     = local.craft_sandbox_firecracker && !contains(keys(local.craft_sandbox_node_groups.sandbox), "cpu_options")
    error_message = "auto must pick Firecracker on Intel .metal types, with no nested virtualization flag."
  }
}

run "auto_falls_back_to_pod" {
  command = plan
  variables {
    craft_sandbox_node_instance_types   = ["m7i.2xlarge"]
    enable_craft_pod_sandbox_node_group = true
  }

  assert {
    condition = (
      local.craft_sandbox_runtime == "pod" &&
      !contains(keys(local.craft_sandbox_node_groups.sandbox.labels), "onyx.app/kvm") &&
      !contains(keys(local.craft_sandbox_node_groups.sandbox), "cpu_options") &&
      local.craft_sandbox_node_groups.sandbox.block_device_mappings.xvda.ebs.iops == 3000
    )
    error_message = "auto must pick the pod runtime on types without /dev/kvm, with pod disk defaults."
  }

  assert {
    condition     = length(local.craft_pod_sandbox_node_groups) == 0
    error_message = "The extra pod sandbox group must not be made when auto picks the pod runtime."
  }

  assert {
    condition     = yamldecode(output.sandbox_helm_values).craft.sandboxRuntime == "pod"
    error_message = "A pod-runtime group must output craft.sandboxRuntime: pod."
  }
}

run "auto_mixed_metal_and_nested_is_pod" {
  command = plan
  variables {
    craft_sandbox_node_instance_types = ["m8i.2xlarge", "m7i.metal-24xl"]
  }

  assert {
    condition     = local.craft_sandbox_runtime == "pod"
    error_message = "auto must not pick Firecracker for a mix of metal and nested types."
  }
}

run "sandbox_group_off" {
  command = plan
  variables {
    enable_craft = false
  }

  assert {
    condition = (
      length(local.craft_sandbox_node_groups) == 0 &&
      output.craft_sandbox_runtime == null &&
      yamldecode(output.sandbox_helm_values).craft.sandboxRuntime == "auto"
    )
    error_message = "enable_craft = false must make no sandbox group and keep the chart default runtime."
  }
}

run "rejects_resolved_throughput_above_gp3_ratio" {
  command = plan
  variables {
    craft_sandbox_runtime              = "pod"
    craft_sandbox_node_disk_throughput = 1000
  }
  expect_failures = [terraform_data.craft_sandbox_disk_check]
}

run "optional_node_groups_and_addons_plan" {
  command = plan

  variables {
    enable_gpu_node       = true
    enable_craft          = true
    craft_sandbox_runtime = "pod"
    enable_network_policy = true
  }

  assert {
    condition = (
      toset(keys(module.eks.cluster_addons)) == toset(["vpc-cni"]) &&
      !try(local.cluster_addons["vpc-cni"].before_compute, false) &&
      jsondecode(local.cluster_addons["vpc-cni"].configuration_values).enableNetworkPolicy == "true"
    )
    error_message = "enable_network_policy alone must keep adopting only the CNI, at its old address (not before_compute)."
  }

  assert {
    condition     = local.craft_sandbox_node_groups.sandbox.metadata_options.http_put_response_hop_limit == 1
    error_message = "The sandbox node group must keep IMDS hop limit 1 so sandboxed pods cannot reach node credentials."
  }

  assert {
    condition = (
      !contains(keys(local.craft_sandbox_node_groups.sandbox.labels), "onyx.app/kvm") &&
      !contains(keys(local.craft_sandbox_node_groups.sandbox), "cpu_options") &&
      !contains(keys(local.craft_sandbox_node_groups.sandbox), "capacity_type")
    )
    error_message = "The pod runtime must leave the sandbox node group unchanged: no kvm label, cpu_options or capacity_type."
  }

  assert {
    condition = [for t in local.craft_sandbox_node_groups.sandbox.taints : "${t.key}=${t.value}:${t.effect}"] == [
      "workload=sandbox:NO_SCHEDULE",
    ]
    error_message = "Pod-runtime sandbox nodes carry only the workload taint, so pod sandboxes still land there."
  }

  assert {
    condition     = length(local.craft_pod_sandbox_node_groups) == 0 && !contains(keys(module.eks.eks_managed_node_groups), "sandbox_pod")
    error_message = "The extra pod sandbox group is off by default, so other stacks plan no change."
  }

  assert {
    condition = (
      local.craft_sandbox_node_groups.sandbox.block_device_mappings.xvda.ebs.iops == 3000 &&
      local.craft_sandbox_node_groups.sandbox.block_device_mappings.xvda.ebs.throughput == 125
    )
    error_message = "Pod-runtime sandbox disk IOPS and throughput must stay at 3000 and 125."
  }
}

run "firecracker_nested_plan" {
  command = plan

  variables {
    enable_craft                       = true
    craft_sandbox_runtime              = "firecracker"
    craft_sandbox_node_instance_types  = ["m8i.2xlarge", "c8i-flex.4xlarge"]
    craft_sandbox_node_disk_iops       = 6000
    craft_sandbox_node_disk_throughput = 500
  }

  assert {
    condition     = local.craft_sandbox_node_groups.sandbox.cpu_options.nested_virtualization == "enabled"
    error_message = "Firecracker on non-metal types must turn on nested virtualization."
  }

  assert {
    condition = (
      local.craft_sandbox_node_groups.sandbox.labels["onyx.app/kvm"] == "true" &&
      local.craft_sandbox_node_groups.sandbox.labels["onyx.app/workload"] == "sandbox"
    )
    error_message = "Firecracker sandbox nodes must keep the workload label and add onyx.app/kvm=true."
  }

  assert {
    condition = [for t in local.craft_sandbox_node_groups.sandbox.taints : "${t.key}=${t.value}:${t.effect}"] == [
      "workload=sandbox:NO_SCHEDULE",
      "onyx.app/kvm=true:NO_SCHEDULE",
    ]
    error_message = "Firecracker sandbox nodes must add the onyx.app/kvm taint, so pod sandboxes stay off."
  }

  assert {
    condition = toset([for t in module.eks.eks_managed_node_groups["sandbox"].node_group_taints : "${t.key}=${t.value}:${t.effect}"]) == toset([
      "workload=sandbox:NO_SCHEDULE",
      "onyx.app/kvm=true:NO_SCHEDULE",
    ])
    error_message = "Both sandbox taints must reach the managed node group."
  }

  assert {
    condition     = local.craft_sandbox_node_groups.sandbox.capacity_type == "ON_DEMAND"
    error_message = "Firecracker sandbox nodes must be on-demand, never spot."
  }

  assert {
    condition     = local.craft_sandbox_node_groups.sandbox.metadata_options.http_put_response_hop_limit == 1
    error_message = "Firecracker sandbox nodes must keep IMDS hop limit 1."
  }

  assert {
    condition = (
      local.craft_sandbox_node_groups.sandbox.block_device_mappings.xvda.ebs.iops == 6000 &&
      local.craft_sandbox_node_groups.sandbox.block_device_mappings.xvda.ebs.throughput == 500
    )
    error_message = "Sandbox disk IOPS and throughput must follow the variables."
  }

  assert {
    condition = (
      length(local.craft_sandbox_node_groups.sandbox.cloudinit_pre_nodeadm) == 1 &&
      local.craft_sandbox_node_groups.sandbox.cloudinit_pre_nodeadm[0].content_type == "text/x-shellscript" &&
      strcontains(local.craft_sandbox_node_groups.sandbox.cloudinit_pre_nodeadm[0].content, "sysctl -w vm.max_map_count=1048576") &&
      strcontains(local.craft_sandbox_node_groups.sandbox.cloudinit_pre_nodeadm[0].content, "vm.max_map_count = 1048576")
    )
    error_message = "Firecracker sandbox nodes must set and persist vm.max_map_count 1048576 (AL2023 ships 524288)."
  }
}

run "firecracker_metal_plan" {
  command = plan

  variables {
    enable_craft                      = true
    craft_sandbox_runtime             = "firecracker"
    craft_sandbox_node_instance_types = ["m7i.metal-24xl", "c6i.metal"]
  }

  assert {
    condition     = !contains(keys(local.craft_sandbox_node_groups.sandbox), "cpu_options")
    error_message = "Metal types expose /dev/kvm directly and must not set nested virtualization."
  }

  assert {
    condition     = local.craft_sandbox_node_groups.sandbox.labels["onyx.app/kvm"] == "true"
    error_message = "Metal Firecracker sandbox nodes must have the onyx.app/kvm=true label."
  }

  assert {
    condition     = strcontains(local.craft_sandbox_node_groups.sandbox.cloudinit_pre_nodeadm[0].content, "vm.max_map_count=1048576")
    error_message = "Metal Firecracker sandbox nodes must also set vm.max_map_count 1048576."
  }
}

run "firecracker_rejects_m7i_nested" {
  command = plan
  variables {
    enable_craft                      = true
    craft_sandbox_runtime             = "firecracker"
    craft_sandbox_node_instance_types = ["m7i.2xlarge"]
  }
  expect_failures = [var.craft_sandbox_runtime]
}

run "firecracker_rejects_graviton" {
  command = plan
  variables {
    enable_craft                      = true
    craft_sandbox_runtime             = "firecracker"
    craft_sandbox_node_instance_types = ["m8g.2xlarge"]
  }
  expect_failures = [var.craft_sandbox_runtime]
}

run "firecracker_rejects_amd" {
  command = plan
  variables {
    enable_craft                      = true
    craft_sandbox_runtime             = "firecracker"
    craft_sandbox_node_instance_types = ["m8a.2xlarge"]
  }
  expect_failures = [var.craft_sandbox_runtime]
}

run "firecracker_rejects_amd_and_graviton_metal" {
  command = plan
  variables {
    enable_craft                      = true
    craft_sandbox_runtime             = "firecracker"
    craft_sandbox_node_instance_types = ["m7a.metal-48xl", "c7g.metal", "a1.metal"]
  }
  expect_failures = [var.craft_sandbox_runtime]
}

run "firecracker_rejects_mixed_metal_and_nested" {
  command = plan
  variables {
    enable_craft                      = true
    craft_sandbox_runtime             = "firecracker"
    craft_sandbox_node_instance_types = ["m8i.2xlarge", "m7i.metal-24xl"]
  }
  expect_failures = [var.craft_sandbox_runtime]
}

run "pod_runtime_accepts_any_type" {
  command = plan
  variables {
    enable_craft                      = true
    craft_sandbox_runtime             = "pod"
    craft_sandbox_node_instance_types = ["m7a.2xlarge"]
  }

  assert {
    condition     = !contains(keys(local.craft_sandbox_node_groups.sandbox), "cloudinit_pre_nodeadm")
    error_message = "The pod runtime must not add user data, so its nodes do not roll."
  }
}

run "rejects_unknown_runtime" {
  command = plan
  variables {
    craft_sandbox_runtime = "kata"
  }
  expect_failures = [var.craft_sandbox_runtime]
}

run "rejects_throughput_above_gp3_ratio" {
  command = plan
  variables {
    craft_sandbox_node_disk_iops       = 3000
    craft_sandbox_node_disk_throughput = 1000
  }
  expect_failures = [var.craft_sandbox_node_disk_throughput]
}

run "firecracker_with_pod_sandbox_group" {
  command = plan
  variables {
    enable_craft                        = true
    craft_sandbox_runtime               = "firecracker"
    craft_sandbox_node_instance_types   = ["m8i.4xlarge"]
    craft_sandbox_node_disk_iops        = 6000
    craft_sandbox_node_disk_throughput  = 500
    enable_craft_pod_sandbox_node_group = true
  }

  assert {
    condition = (
      local.craft_pod_sandbox_node_groups.sandbox_pod.labels == { "onyx.app/workload" = "sandbox" } &&
      [for t in local.craft_pod_sandbox_node_groups.sandbox_pod.taints : "${t.key}=${t.value}:${t.effect}"] == ["workload=sandbox:NO_SCHEDULE"]
    )
    error_message = "The pod sandbox group must match the chart's sandboxPod selector and toleration, with no onyx.app/kvm label or taint."
  }

  assert {
    condition = (
      local.craft_pod_sandbox_node_groups.sandbox_pod.instance_types == tolist(["m8i.xlarge"]) &&
      local.craft_pod_sandbox_node_groups.sandbox_pod.min_size == 1 &&
      local.craft_pod_sandbox_node_groups.sandbox_pod.max_size == 2 &&
      local.craft_pod_sandbox_node_groups.sandbox_pod.desired_size == 1
    )
    error_message = "The pod sandbox group defaults to one m8i.xlarge, max 2."
  }

  assert {
    condition = (
      local.craft_pod_sandbox_node_groups.sandbox_pod.metadata_options.http_put_response_hop_limit == 1 &&
      local.craft_pod_sandbox_node_groups.sandbox_pod.block_device_mappings.xvda.ebs.iops == 3000 &&
      local.craft_pod_sandbox_node_groups.sandbox_pod.tags["k8s.io/cluster-autoscaler/enabled"] == "true"
    )
    error_message = "The pod sandbox group keeps IMDS hop limit 1, baseline gp3 and the autoscaler tags."
  }

  assert {
    condition = (
      !contains(keys(local.craft_pod_sandbox_node_groups.sandbox_pod), "cpu_options") &&
      !contains(keys(local.craft_pod_sandbox_node_groups.sandbox_pod), "cloudinit_pre_nodeadm")
    )
    error_message = "The pod sandbox group gets no nested virtualization and no Firecracker user data."
  }

  assert {
    condition     = contains(keys(module.eks.eks_managed_node_groups), "sandbox_pod") && contains(keys(module.eks.eks_managed_node_groups), "sandbox")
    error_message = "Both sandbox groups must reach the upstream module."
  }

  assert {
    condition     = local.craft_sandbox_node_groups.sandbox.labels["onyx.app/kvm"] == "true"
    error_message = "The Firecracker group keeps its own label next to the pod group."
  }
}

run "pod_sandbox_group_needs_firecracker" {
  command = plan
  variables {
    enable_craft                        = true
    craft_sandbox_runtime               = "pod"
    enable_craft_pod_sandbox_node_group = true
  }
  expect_failures = [var.enable_craft_pod_sandbox_node_group]
}

# A new cluster: upstream v21 creates no default addons, so without these the
# nodes never become Ready.
run "new_cluster_core_addons_plan" {
  command = plan

  variables {
    manage_core_addons = true
  }

  assert {
    condition     = toset(keys(module.eks.cluster_addons)) == toset(["coredns", "kube-proxy", "vpc-cni"])
    error_message = "manage_core_addons must install vpc-cni, kube-proxy and CoreDNS."
  }

  assert {
    condition     = try(local.cluster_addons["vpc-cni"].before_compute, false)
    error_message = "The CNI must be installed before the node groups, or the nodes never become Ready."
  }

  assert {
    condition     = jsondecode(local.cluster_addons["vpc-cni"].configuration_values).enableNetworkPolicy == "true"
    error_message = "manage_core_addons turns on NetworkPolicy enforcement, so new clusters do not need enable_network_policy."
  }
}

# Upstream keeps a before_compute CNI and an after-compute CNI in different
# resources. On a cluster that already has enable_network_policy, adding
# manage_core_addons would move the CNI and replace it (a CNI outage).
run "core_addons_refuse_network_policy_cluster" {
  command = plan

  variables {
    manage_core_addons    = true
    enable_network_policy = true
  }

  expect_failures = [var.manage_core_addons]
}
