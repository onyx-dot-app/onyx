# Onyx AWS modules

## Overview
This directory contains Terraform modules to provision the core AWS infrastructure for Onyx:

- `vpc`: Creates a VPC with public/private subnets sized for EKS, an optional S3 gateway endpoint, and VPC flow logs
- `eks`: Provisions an Amazon EKS cluster, essential addons (EBS CSI, metrics server, cluster autoscaler), and optional IRSA for S3 and RDS access
- `postgres`: Creates an Amazon RDS for PostgreSQL instance, CloudWatch alarms, and returns a connection URL
- `redis`: Creates an ElastiCache for Redis replication group with CloudWatch alarms
- `s3`: Creates an S3 bucket with versioning, encryption, lifecycle rules, and a scoped bucket policy
- `opensearch`: Creates an Amazon OpenSearch domain for managed search workloads, with CloudWatch alarms
- `onyx`: A higher-level composition that wires the above modules together for a complete, opinionated stack

Use the `onyx` module if you want a working EKS + Postgres + Redis + S3 stack with sane defaults. Use the individual modules if you need more granular control.

These are the same modules Onyx runs for its own managed deployments. The managed
deployments add operational wiring on top (alert routing, secret management, log
aggregation) but provision the underlying AWS infrastructure from exactly this code.

## Consuming these modules from another repository

The quickstart below uses local paths. To consume the modules from somewhere
else, point `source` at this repository and pin a ref:

```hcl
module "vpc" {
  source   = "git::https://github.com/onyx-dot-app/onyx.git//deployment/terraform/modules/aws/vpc?ref=tf/v1.0.2"
  vpc_name = "onyx-vpc"
}
```

Releases are tagged `tf/vX.Y.Z`, versioned independently of Onyx product
releases. A commit sha works as a `ref` too, and is the better choice for
automated consumers: a sha cannot be moved, where a tag can. Terraform clones
the whole repository either way, so there is no meaningful speed difference.

Pin something. Without a `ref` Terraform tracks the default branch, so an
unrelated merge can change your infrastructure.

## Quickstart (copy/paste)
The snippet below shows a minimal working example that:
- Sets up providers
- Waits for EKS to be ready
- Configures `kubernetes` and `helm` providers against the created cluster
- Provisions the full Onyx AWS stack via the `onyx` module

```hcl
locals {
  region            = "us-west-2"
  postgres_username = "pgusername"
  # Supply this from a secret store or TF_VAR_ in anything but a scratch stack.
  postgres_password = "your-postgres-password"
}

provider "aws" {
  region = local.region
}

module "onyx" {
  # If your root module is next to this modules/ directory:
  # source = "./modules/aws/onyx"
  # If referencing from this repo as a template, adjust the path accordingly.
  source = "./modules/aws/onyx"

  region            = local.region
  name              = "onyx"            # used as a prefix and workspace-aware
  postgres_username = local.postgres_username
  postgres_password = local.postgres_password
  # create_vpc    = true  # default true; set to false to use an existing VPC (see below)

  # New cluster: install vpc-cni, kube-proxy and CoreDNS (see "Core addons on new clusters").
  manage_core_addons = true
}

resource "null_resource" "wait_for_cluster" {
  provisioner "local-exec" {
    command = "aws eks wait cluster-active --name ${module.onyx.cluster_name} --region ${local.region}"
  }
}

data "aws_eks_cluster" "eks" {
  name       = module.onyx.cluster_name
  depends_on = [null_resource.wait_for_cluster]
}

data "aws_eks_cluster_auth" "eks" {
  name       = module.onyx.cluster_name
  depends_on = [null_resource.wait_for_cluster]
}

provider "kubernetes" {
  host                   = data.aws_eks_cluster.eks.endpoint
  cluster_ca_certificate = base64decode(data.aws_eks_cluster.eks.certificate_authority[0].data)
  token                  = data.aws_eks_cluster_auth.eks.token
}

provider "helm" {
  kubernetes {
    host                   = data.aws_eks_cluster.eks.endpoint
    cluster_ca_certificate = base64decode(data.aws_eks_cluster.eks.certificate_authority[0].data)
    token                  = data.aws_eks_cluster_auth.eks.token
  }
}

# Optional: expose handy outputs at the root module level
output "cluster_name" {
  value = module.onyx.cluster_name
}
output "postgres_connection_url" {
  value     = "postgres://${urlencode(local.postgres_username)}:${urlencode(local.postgres_password)}@${module.onyx.postgres_address}:${module.onyx.postgres_port}/${module.onyx.postgres_db_name}"
  sensitive = true
}
output "redis_connection_url" {
  value     = module.onyx.redis_connection_url
  sensitive = true
}
```

Apply with:

```bash
terraform init
terraform apply
```

## T-shirt sizing
The `onyx` module takes a `size` input (`small` | `medium` | `large`, default `medium`) that sets
coherent defaults for every compute and data-plane knob. Pick a tier from your expected scale:

| Tier | Users | Documents |
|---|---|---|
| `small` | up to ~200 | < ~500k |
| `medium` | ~200–1,000 | ~0.5–2M |
| `large` | 1,000+ | multi-million |

What each tier provisions:

| Setting | small | medium | large |
|---|---|---|---|
| Main EKS node group | m7i.2xlarge ×1–3³ | m7i.4xlarge ×1–5 | m7i.4xlarge ×2–8 |
| Document-index node¹ | none³ | m6i.2xlarge, 100 GB | r6i.4xlarge, 512 GB |
| RDS Postgres | db.t4g.large, 64→256 GB | db.t4g.large, 128→512 GB | db.m7g.xlarge, 256→1024 GB |
| ElastiCache Redis | cache.m6g.large | cache.m6g.xlarge | cache.m6g.2xlarge |
| OpenSearch data² | r7g.large.search ×1, 256 GB | r8g.xlarge.search ×1, 512 GB | r8g.2xlarge.search ×1, 1 TB (12k IOPS) |
| OpenSearch masters² | 3× m7g.medium.search | 3× m7g.medium.search | 3× m7g.medium.search |

Pair each tier with the matching sizing snippets from the Helm chart's
`deployment/helm/charts/onyx/SIZING.md` (chart ≥ 0.8.0) — the tiers here size the
infrastructure, the chart snippets size the workloads on it.

¹ The dedicated index node group only matters when running the document index in-cluster
(the Helm chart's bundled OpenSearch StatefulSet). It is created tainted
(`vespa-dedicated=true`), so the StatefulSet must carry the toleration *and* nodeSelector
from SIZING.md's placement snippet to use it. If you point the chart at a managed
OpenSearch domain instead (`enable_opensearch = true` + disable the bundled OpenSearch in
chart values), set `vespa_node_enabled = false` so the node group isn't created at all.
² Only created when `enable_opensearch = true`. All tiers default to a single data node
without zone awareness; RDS is likewise single-AZ. For HA, set
`opensearch_instance_count = 3`, `opensearch_zone_awareness_enabled = true` (and optionally
`opensearch_multi_az_with_standby_enabled = true`).
³ The small tier creates no index node group — the small chart sizing fits the in-cluster
index on the main nodes. With chart ≥ 0.8.0 and SIZING.md's small snippets the whole stack
fits one m7i.2xlarge (external Postgres/Redis/S3); with plain chart defaults the
autoscaler settles at two nodes. Set `vespa_node_enabled = true` to add the dedicated
node back.

These defaults are calibrated from Onyx's own managed production fleet: memory, not CPU, is
the binding dimension on the Kubernetes side, and the burstable `db.t4g.large` holds up to
roughly the medium tier before CPU peaks make a fixed-performance class worthwhile.

Every value in the table is just a default — any sizing variable set to a non-null value
(e.g. `postgres_instance_type`, `opensearch_instance_type`, `main_node_max_size`) overrides
its tier.

**Upgrading from a pre-sizing version of these modules:** the previous hardcoded defaults
were `db.t4g.large` with 20 GB gp2 and no storage autoscaling, `cache.m6g.xlarge`, and a
3×r8g.large multi-AZ OpenSearch domain. The default `medium` tier keeps the same EKS node
groups and Redis node type, and grows Postgres storage online (gp2→gp3 conversion is also
online; storage can never shrink).

⚠️ If you enabled OpenSearch and relied on the old defaults, applying `medium` **replaces
the domain and loses its index data**: a single-AZ domain must live in exactly one subnet,
and the Terraform AWS provider marks `vpc_options` as ForceNew, so the 3-subnet → 1-subnet
change destroys and recreates the domain (capacity-only changes that don't touch subnets —
instance type/count, masters, EBS — are in-place blue/green updates). To keep the old
topology, pin it explicitly: `opensearch_instance_count = 3`,
`opensearch_zone_awareness_enabled = true`, `opensearch_multi_az_with_standby_enabled =
true`, `opensearch_dedicated_master_type = "m7g.large.search"`,
`opensearch_instance_type = "r8g.large.search"`. To adopt the new shape on an existing
domain, take a manual snapshot first and plan a restore. Either way, check `terraform
plan` for `-/+ destroy and then create replacement` on the domain before applying.

### Using an existing VPC
If you already have a VPC and subnets, disable VPC creation and provide IDs, CIDR, and the ID of the existing S3 gateway endpoint in that VPC:

```hcl
module "onyx" {
  source = "./modules/aws/onyx"

  region            = local.region
  name              = "onyx"
  postgres_username = "pgusername"
  postgres_password = "your-postgres-password"

  # New cluster: install vpc-cni, kube-proxy and CoreDNS (see "Core addons on new clusters").
  manage_core_addons = true

  create_vpc       = false
  vpc_id           = "vpc-xxxxxxxx"
  private_subnets  = ["subnet-aaaa", "subnet-bbbb", "subnet-cccc"]
  public_subnets   = ["subnet-dddd", "subnet-eeee", "subnet-ffff"]
  vpc_cidr_block   = "10.0.0.0/16"
  s3_vpc_endpoint_id = "vpce-xxxxxxxxxxxxxxxxx"
}
```

### Accounts that require a permissions boundary on new roles
Some AWS accounts let operators create IAM roles only if each role carries a set permissions boundary. Pass that boundary, and optionally an IAM path, to apply it to every role the stack creates (VPC flow logs, EKS cluster and node groups, EBS CSI, workload, load balancer controller and cluster autoscaler roles):

```hcl
module "onyx" {
  source = "./modules/aws/onyx"
  # ...
  iam_role_permissions_boundary = "arn:aws:iam::123456789012:policy/MyBoundary"
  iam_role_path                 = "/bounded/"
}
```

Both default to null, which leaves existing stacks unchanged. Setting `iam_role_path` on an existing stack replaces its roles, so set it only on new stacks.

### Pinning the cluster admin
By default the EKS module gives cluster-admin, and the cluster's KMS key administrator role, to whoever runs Terraform. If a different person or role applies later, the plan replaces that access entry and rewrites the key policy. Pin both to one principal:

```hcl
module "onyx" {
  source = "./modules/aws/onyx"
  # ...
  cluster_admin_principal_arn = "arn:aws:iam::123456789012:role/aws-reserved/sso.amazonaws.com/us-east-2/AWSReservedSSO_AdministratorAccess_abc123"
}
```

On an existing cluster, set it to the principal in the current `cluster_creator` access entry (`terraform state show 'module.onyx.module.eks.module.eks.aws_eks_access_entry.this["cluster_creator"]'`). The pinned entry reuses the same Terraform addresses, so that plans no changes.

## What each module does

### `onyx`
- Orchestrates `vpc`, `eks`, `postgres`, `redis`, and `s3`
- Names resources using `name` and the current Terraform workspace
- Exposes convenient outputs:
  - `cluster_name`, `oidc_provider`, `oidc_provider_arn`, `workload_irsa_role_arn`
  - `postgres_endpoint`, `postgres_port`, `postgres_db_name`, `postgres_username` (sensitive), `postgres_dbi_resource_id`
  - `redis_connection_url` (sensitive): hostname:port
  - `opensearch_endpoint`, `opensearch_dashboard_endpoint`, `opensearch_domain_arn` (null unless `enable_opensearch`)
  - `sandbox_archive_bucket_name`, `sandbox_archive_kms_key_arn` (null unless `enable_sandbox_archive_bucket`)

Inputs (common):
- `name` (default `onyx`), `region` (default `us-west-2`), `tags`
- `size` (`small`/`medium`/`large`, default `medium`) — see "T-shirt sizing" above — plus per-setting overrides (`main_node_*`, `vespa_node_*`, `postgres_instance_type`, `postgres_storage_gb`, `redis_instance_type`, `opensearch_*`)
- `postgres_username`, `postgres_password`, `postgres_multi_az`
- `redis_auth_token`: required unless `enable_redis_iam_auth` is true, because the
  Redis module enables transit encryption and AWS requires a token in that case
- `create_vpc` (default true) or existing VPC details and `s3_vpc_endpoint_id`
- `single_nat_gateway` (default false): one NAT gateway per AZ. Set true to trade AZ independence for cost
- WAF controls such as `waf_allowed_ip_cidrs`, `waf_blocked_ip_cidrs`, `waf_common_rule_set_count_rules`, rate limits, geo restrictions, and logging retention
- `node_imds_hop_limit` (default 1): passed to `eks`. See "Node instance metadata" under `eks`
- Optional OpenSearch controls such as `enable_opensearch`, sizing, credentials, and log retention
- `alarm_actions`: SNS topic ARNs for the CloudWatch alarms created by the data-plane modules. Empty (the default) leaves the alarms in place but notifying nothing
- `manage_core_addons` (default false): set true for a new cluster. See "Core addons on new clusters" under `eks`
- Optional extras: `enable_upload_bucket`, `enable_gpu_node`, `enable_network_policy`
- `enable_craft` (default true): the sandbox node group. With the default
  `craft_sandbox_runtime = "auto"` it is a Firecracker group. See "Chat
  sandboxes on Firecracker" below
- `enable_sandbox_archive_bucket` (default false): a bucket reserved for chat
  sandbox session archives. No Onyx service writes to it yet. See "Sandbox
  archive bucket" below

### `vpc`
- Builds a VPC sized for EKS with multiple private and public subnets
- Creates an S3 gateway VPC endpoint (`create_s3_vpc_endpoint`, default true)
- Publishes VPC flow logs to CloudWatch with a minimal IAM role
- Manages the default network ACL, which the subnets use. `default_network_acl_ingress` and
  `default_network_acl_egress` default to the upstream allow-all rules. To block a range at the
  network edge, add a `deny` rule with a `rule_no` lower than 100 and keep the allow rules.
  `manage_default_network_acl` (default true) is passed to the upstream module
- Outputs: `vpc_id`, `private_subnets`, `public_subnets`, `vpc_cidr_block`, `nat_gateway_public_ips`, `s3_vpc_endpoint_id`

### `eks`
- Creates the EKS cluster and node groups
- Enables addons: EBS CSI driver, metrics server, cluster autoscaler
- Optionally configures IRSA for S3 access to specified buckets
- Outputs: `cluster_name`, `cluster_endpoint`, `cluster_certificate_authority_data`,
  `oidc_provider`, `oidc_provider_arn`, `cluster_security_group_id`, `node_security_group_id`,
  and `workload_irsa_role_arn` / `workload_irsa_service_account_subjects` when `s3_bucket_names` is set

Key inputs include:
- `cluster_name`, `cluster_version` (default `1.33`)
- `vpc_id`, `subnet_ids`
- `public_cluster_enabled` (default true), `private_cluster_enabled` (default true)
- `cluster_endpoint_public_access_cidrs` (default `[]`). Empty denies all public API access. Set it when `public_cluster_enabled` is true and you need to reach the API server
- `eks_managed_node_groups` (defaults include a main group and a dedicated document-index group, legacy key `vespa`, with GP3 volumes)
- `s3_bucket_names` (optional list). If set, creates an IRSA role and Kubernetes service account for S3 access
- `manage_core_addons` (default false). See below
- `node_imds_hop_limit` (default 1). See "Node instance metadata" below

#### Node instance metadata
By default, node groups require IMDSv2. A group in `eks_managed_node_groups` that sets its own
`metadata_options` keeps them. `node_imds_hop_limit` sets the hop limit on the main,
document-index, and GPU node groups, and on each group in `eks_managed_node_groups` that does not
set its own `metadata_options`. With the default of 1, pods on the pod network cannot get the
node IAM role credentials from IMDS. Pods with `hostNetwork: true` still can. The sandbox node groups always use 1.

The AWS Load Balancer Controller gets `vpcId` and `region` from the module, so it does not read
them from IMDS. Pods that use IRSA do not use IMDS for credentials. If one of your pods needs the
node role, set `node_imds_hop_limit = 2`.

#### Core addons on new clusters

Set `manage_core_addons = true` when you create a new cluster. The upstream EKS module v21 creates a cluster
without vpc-cni, kube-proxy, and CoreDNS, so without this the nodes never become Ready
("cni plugin not initialized"). With `true`, the module installs the three as EKS addons, installs
vpc-cni before the node groups, and turns on NetworkPolicy enforcement. `vpc_cni_addon_version` pins the vpc-cni version.
Do not also set `enable_network_policy`: the module refuses the combination.

Keep `false` on a cluster that already runs these components (for example a cluster made with module v20),
and use `enable_network_policy = true` there to turn on enforcement. On a cluster that already has
`enable_network_policy = true`, do not switch to `manage_core_addons`: the CNI addon would move to another
Terraform resource, and Terraform would replace the running CNI.

### `postgres`
- Amazon RDS for PostgreSQL with parameterized instance size, storage, version
- Accepts VPC/subnets and ingress CIDRs; returns a ready-to-use connection URL
- Creates CloudWatch alarms for CPU, freeable memory, free storage, IOPS, and
  connection count. Set `alarm_actions` to an SNS topic ARN to be notified;
  leave it empty and the alarms exist but notify nothing

### `redis`
- ElastiCache for Redis (transit encryption enabled by default)
- Supports optional `auth_token`, IAM authentication, and instance sizing
- Creates CloudWatch alarms for memory usage, engine CPU, and swap. Set
  `alarm_actions` to route them to SNS
- Outputs endpoint, port, and whether SSL is enabled

### `s3`
- Creates an S3 bucket for file storage with versioning, server-side encryption
  (`aws:kms`, or `AES256` when anonymous read is enabled), a public access block,
  and lifecycle rules for noncurrent versions, expiration, and IA transition
- Always attaches a module-owned bucket policy with a `DenyInsecureTransport`
  statement, so the bucket rejects requests that do not use TLS. The module owns
  the whole policy: do not edit it outside Terraform, or the next apply replaces
  your changes. To keep custom statements, pass them as JSON documents via
  `additional_policy_documents`; the module merges them into its policy. Custom
  statements cannot replace the module's own statements — on a SID collision the
  module statement wins. Do not serve a module bucket through an S3 static
  website endpoint; those endpoints are HTTP-only, so the deny blocks them
- Access can be scoped to an S3 gateway VPC endpoint (`s3_vpc_endpoint_id`), and
  optionally to source IPs or VPCs (`allow_anonymous_read` with
  `allowed_source_ips` / `allowed_vpc_ids`)
- `create_kms_key` (default false) creates a customer-managed KMS key with
  rotation and an `alias/<bucket_name>` alias (dots become hyphens), and
  encrypts the bucket with it. It cannot be combined with `kms_key_id` or
  `allow_anonymous_read`. Output: `kms_key_arn` (the created key, null when off)
- `abort_incomplete_multipart_upload_days` (default 0, off) removes unfinished
  multipart uploads

#### Sandbox archive bucket

`onyx` creates a second `s3` instance when `enable_sandbox_archive_bucket` is
true. The bucket is reserved for chat sandbox session archives. No Onyx
service writes to it yet: session saves go to the normal Onyx file store. The
bucket has:

- Its own KMS key (`create_kms_key = true`), with rotation
- Public access blocked, TLS required, versioning on
- Objects expire after `sandbox_archive_expiration_days` (default 30).
  Noncurrent versions expire after `sandbox_archive_noncurrent_expiration_days`
  (default 7). Unfinished multipart uploads are removed after 7 days
- No Intelligent-Tiering, because objects are short-lived
- No node or pod role gets access. The bucket is not in `s3_bucket_names` and
  has no VPC endpoint grant. The api_server will hand out presigned URLs
- The plan fails if `sandbox_archive_bucket_name` equals the file store or
  upload bucket name, so the expiry rules cannot reach those buckets

### `opensearch`
- Creates an Amazon OpenSearch domain inside the VPC
- Supports custom subnets, security groups, fine-grained access control, encryption, and CloudWatch log publishing
- Creates CloudWatch alarms for cluster status, node count, free storage, JVM
  memory pressure, and write-blocked indices. Set `alarm_actions` to route them to SNS
- Outputs domain endpoints, ARN, and the managed security group ID when it creates one

## Upgrading from an earlier version of these modules

These modules were realigned with the versions Onyx runs in production. If you
applied an earlier revision, note the following before your next `terraform apply`.

**Onyx v6: the sandbox node group is on by default.** `enable_craft` now
defaults to true and `craft_sandbox_runtime` to `"auto"`, which picks
Firecracker on the default `m8i.2xlarge`. The sandbox disk IOPS and throughput
now default to 6000 and 500 with Firecracker. Before you apply:

- For no sandbox nodes, set `enable_craft = false`.
- To keep an existing pod sandbox group, set `craft_sandbox_runtime = "pod"`.
  Otherwise the group gets the `onyx.app/kvm` taint and EKS rolls its nodes,
  and pod sandboxes no longer schedule there.
- To keep the old disk values, set `craft_sandbox_node_disk_iops = 3000` and
  `craft_sandbox_node_disk_throughput = 125`.

**Renamed resources are handled for you.** The modules ship `moved` blocks that
relabel state in place, so the plan shows moves rather than destroy/create:

| Module | Old address | New address |
|---|---|---|
| `s3` | `aws_s3_bucket.bucket` | `aws_s3_bucket.this` |
| `s3` | `aws_s3_bucket_policy.bucket_policy` | `aws_s3_bucket_policy.anonymous_read[0]` |
| `vpc` | `aws_vpc_endpoint.s3` | `aws_vpc_endpoint.s3[0]` |
| `redis` | `aws_security_group.redis_sg` | `aws_security_group.redis_sg[0]` |
| `postgres` | `aws_db_subnet_group.this` | `aws_db_subnet_group.this[0]` |
| `postgres` | `aws_security_group.this` | `aws_security_group.this[0]` |

**Review the plan before applying.** Expect in-place updates where the new
modules add settings the old ones did not manage:
- `s3` now manages versioning, encryption, a public access block, and lifecycle rules
- `s3` now attaches a bucket policy to every bucket, not only when anonymous
  read or a VPC endpoint grant is configured. The policy denies non-TLS
  requests. If you attached your own policy to a module bucket outside
  Terraform, the apply replaces it. Before you apply, move those statements
  into `additional_policy_documents` on the `s3` module (on the `onyx` module:
  `s3_additional_policy_documents` / `s3_upload_additional_policy_documents`)
- `vpc` now creates flow logs and their IAM role
- `postgres`, `redis`, and `opensearch` now create CloudWatch alarms
- `postgres` now manages Multi-AZ (default false). If you enabled a standby
  outside Terraform, set `postgres_multi_az = true` on the `onyx` module (or
  `multi_az` on the `postgres` module) before applying, or the standby is removed
- `eks` now enables the private API endpoint by default (`private_cluster_enabled`).
  This is additive and does not remove public access

**`cluster_endpoint_public_access_cidrs` now defaults to `[]`.** If you relied on
the previous default, set the value explicitly before applying.

**The Craft sandbox node group's key changed** from `craft_sandbox` to `sandbox`.
A `moved` block handles the relabel, so the group is not recreated.

### AWS provider 6 and EKS module v21

The `eks`, `onyx`, `vpc`, `opensearch`, `redis` and `waf` modules now need AWS
provider `~> 6.59`. The `s3` and `postgres` modules still allow `>= 5.100, < 7.0`.
The `eks` module uses `terraform-aws-modules/eks/aws` `~> 21.23` (was `~> 20.0`),
which resolves to a release that needs AWS provider 6.59 or later. EKS module
21.23 is the first version with the nested-virtualization launch template
option.

Before you upgrade:

1. Allow `hashicorp/aws` `~> 6.59` in your root module.
2. Run `terraform init -upgrade` to update `.terraform.lock.hcl`.
3. Run `terraform plan` and check that it replaces nothing.

**The inputs of these modules did not change.** The `eks` module maps its inputs
to the renamed upstream inputs:

| Upstream v20 input | Upstream v21 input |
|---|---|
| `cluster_name` | `name` |
| `cluster_version` | `kubernetes_version` |
| `cluster_endpoint_public_access` | `endpoint_public_access` |
| `cluster_endpoint_private_access` | `endpoint_private_access` |
| `cluster_endpoint_public_access_cidrs` | `endpoint_public_access_cidrs` |
| `cluster_enabled_log_types` | `enabled_log_types` |
| `cluster_addons` | `addons` |
| `eks_managed_node_group_defaults` | removed; the `eks` module merges defaults into each group |
| `enable_security_groups_for_pods` | removed; the `eks` module attaches `AmazonEKSVPCResourceController` itself |

**The `eks` module keeps the v20 node group defaults.** Upstream v21 changed
them, which would roll every node. The module pins the v20 values: detailed
monitoring on, no automatic move to the latest AMI release, and no EFA-only
network interfaces. The sandbox group keeps hop limit 1.

### IMDS hop limit 1 on all node groups

The `eks` module now sets IMDS hop limit 1 on the main, document-index, and GPU
node groups (was 2), through `node_imds_hop_limit`. This is a security default:
pods can no longer get the node IAM role credentials. The plan shows:
- A new launch template version for each of these node groups. EKS replaces
  their nodes as the update policy of each node group allows (the upstream
  default is up to 33% of the nodes at a time).
- An in-place update of the `aws-load-balancer-controller` Helm release, which
  now sets `vpcId` and `region`. Without these values the controller reads the
  VPC ID from IMDS at start and fails when the hop limit is 1.

Terraform updates the Helm release after the node groups. On an existing
cluster, apply in two steps so the controller never starts on a hop limit 1
node without these values:
1. Set `node_imds_hop_limit = 2` and apply. Only the Helm release changes.
2. Remove the setting and apply. The nodes roll.

To keep hop limit 2, leave `node_imds_hop_limit = 2` on the `eks` or `onyx` module.

**Expected plan changes:**
- One move: the cluster role's `AmazonEKSVPCResourceController` attachment.
- In-place tag updates: upstream v21 no longer adds the
  `terraform-aws-modules = "eks"` tag to the cluster and its KMS key.
- The `vpc` flow log now sets `log_destination`, because provider 6 removed
  `log_group_name`. The value is the ARN the flow log already has, so the plan
  must not replace it.

**If you pass your own `eks_managed_node_groups`:** upstream v21 types each
group, so every attribute must exist in the v21 node group object. Rename
`cluster_version` to `kubernetes_version`. Remove `platform`, `schedules`,
`create_schedule`, `elastic_gpu_specifications`, `elastic_inference_accelerator`,
`placement_group_az` and `placement_group_strategy`. `taints` can be a list or a map.

## Installing the Onyx Helm chart (after Terraform)
Once the cluster is active, deploy application workloads via Helm. You can use the chart in `deployment/helm/charts/onyx`.

```bash
# Set kubeconfig to your new cluster (if you’re not using the TF providers for kubernetes/helm)
aws eks update-kubeconfig --name $(terraform output -raw cluster_name) --region ${AWS_REGION:-us-west-2}

kubectl create namespace onyx --dry-run=client -o yaml | kubectl apply -f -

# If using AWS S3 via IRSA created by the EKS module, consider disabling MinIO
# Replace the path below with the absolute or correct relative path to the onyx Helm chart
helm upgrade --install onyx /path/to/onyx/deployment/helm/charts/onyx \
  --namespace onyx \
  --set minio.enabled=false \
  --set serviceAccount.create=false \
  --set serviceAccount.name=onyx-s3-access
```

Notes:
- The EKS module can create an IRSA role plus a Kubernetes `ServiceAccount` named `onyx-s3-access` (by default in namespace `onyx`) when `s3_bucket_names` is provided. Use that service account in the Helm chart to avoid static S3 credentials.
- If you prefer MinIO inside the cluster, leave `minio.enabled=true` (default) and skip IRSA.

### Chat sandboxes on EKS

Terraform creates the AWS resources for chat sandboxes. Helm creates the Kubernetes
objects. With `craft.sandboxRuntime` `auto` (the default), `firecracker` or `pod`, the chart
creates the `onyx-sandboxes` namespace, the `sandbox` ServiceAccount, the sandbox RBAC,
the sandbox proxy, and the sandbox NetworkPolicies.

- **Sandbox nodes.** `enable_craft` (default true) adds a node group labeled
  `onyx.app/workload=sandbox` and tainted `workload=sandbox:NoSchedule`, with IMDSv2
  and hop limit 1. Sandbox pods select that label and tolerate that taint.
  Other nodes with the same label, taint, and IMDS settings also work.
  Do not attach the EKS primary cluster security group to these nodes. Nodes must
  have exactly one security group tagged `kubernetes.io/cluster/<name>`.
- **Session saves.** The API server and Celery workers store sandbox session saves through
  the normal Onyx file store. Sandboxes need no extra bucket or IAM role. The `sandbox`
  ServiceAccount has no IRSA annotation and does not mount a token.
- **Sandbox proxy.** The proxy reads Postgres and Redis on each request, so it
  needs the same endpoints and network access as the API server. With RDS IAM
  auth, add the rendered proxy ServiceAccount name (`onyx-sandbox-proxy` for
  release `onyx`) to `irsa_additional_service_account_names`, and annotate it
  through `sandboxProxy.serviceAccount.annotations` with `workload_irsa_role_arn`.
- **Manually created objects.** Helm does not install over sandbox RBAC or
  ServiceAccounts that lack Helm ownership metadata. With no sandboxes running,
  delete those objects, then run `helm upgrade`.

Check the result:

```bash
kubectl get nodes -l onyx.app/workload=sandbox
kubectl auth can-i create pods/exec -n onyx-sandboxes \
  --as system:serviceaccount:onyx:<workload-service-account>
kubectl -n onyx-sandboxes get sa sandbox -o yaml
```

To tear down a cluster, run `helm uninstall` before `terraform destroy`. If destroy
fails with `DependencyViolation`, delete orphaned `aws-K8S-*` network interfaces
that the VPC CNI left, then run destroy again.

### Chat sandboxes on Firecracker

Chat sandbox tools run each sandbox as a Firecracker microVM. This
needs `/dev/kvm` on the sandbox nodes. The defaults make a Firecracker group:

```hcl
enable_craft                      = true           # default
craft_sandbox_runtime             = "auto"         # default
craft_sandbox_node_instance_types = ["m8i.2xlarge"] # default
```

`"auto"` picks `"firecracker"` when every type in
`craft_sandbox_node_instance_types` can run it (see the table below), and
`"pod"` when one cannot. Set `"firecracker"` to make the plan fail on a type
that cannot run it. Set `"pod"` to keep a pod sandbox group. Set
`enable_craft = false` for no sandbox nodes.

The `craft_sandbox_runtime` output gives the runtime that the module picked.
The `sandbox_helm_values` output gives the Onyx chart values that match it, so
you set the runtime in Terraform only. Expose it in your root module:

```hcl
output "sandbox_helm_values" {
  value = module.onyx.sandbox_helm_values
}
```

Then pass it to Helm:

```bash
terraform output -raw sandbox_helm_values > sandbox-values.yaml
helm upgrade --install onyx onyx/onyx -n onyx -f values.yaml -f sandbox-values.yaml
```

For a Firecracker group the output is `craft.sandboxRuntime: auto`, the chart
default. The chart then runs the host agent on the `onyx.app/kvm=true` nodes.
The chart defaults select and tolerate the labels and taints below, so you set
no node values.

With the Firecracker runtime, the `eks` module:

- turns on nested virtualization in the launch template (non-metal types only);
- adds the label `onyx.app/kvm=true` and the taint `onyx.app/kvm=true:NoSchedule`;
- sets `vm.max_map_count` to `1048576` with a cloud-init script that runs
  before nodeadm (AL2023 ships `524288`);
- keeps the group on-demand. A spot reclaim stops every microVM on the node;
- keeps IMDSv2 with hop limit 1.

The cluster autoscaler does not add a Firecracker node for microVMs, because
microVMs are not pods. To add nodes for microVM demand, set the chart value
`craft.hostAgent.nodeDemand.enabled=true`. The autoscaler then grows the group
up to `craft_sandbox_node_max_size`, which is the real limit. Keep
`craft_sandbox_node_min_size` at 1 or more: the group has no node-template tags,
so the autoscaler cannot grow it from zero.

Kubelet does not count microVM memory, so only the Firecracker host agent, the
preflight check and the node demand pods tolerate the `onyx.app/kvm` taint. Pod sandboxes do not run
on these nodes. To keep pod sandboxes, add a
small pod sandbox group next to the Firecracker group:

```hcl
enable_craft_pod_sandbox_node_group = true
craft_pod_sandbox_node_instance_types = ["m8i.xlarge"] # default
craft_pod_sandbox_node_min_size       = 1              # default
craft_pod_sandbox_node_max_size       = 2              # default
```

This group has the label `onyx.app/workload=sandbox` and the taint
`workload=sandbox:NoSchedule`, but no `onyx.app/kvm` label or taint. It uses
`craft_sandbox_node_disk_size_gb` with baseline gp3 (3000 IOPS, 125 MiB/s).
EKS updates the taints of an existing node group in place; it does not replace
the nodes. `NoSchedule` does not evict running pods, and the new pod group does
not move them. Pod sandboxes that already run on a Firecracker node stay there
until they stop. Let those sandboxes finish, and check that no such pod is left:

```bash
kubectl get pods -n onyx-sandboxes -o wide --field-selector spec.nodeName=<firecracker node>
```

A change of the picked runtime makes a new launch template version (user data,
and nested virtualization on non-metal types), so EKS rolls the sandbox nodes.
`craft_sandbox_node_disk_iops` and `_throughput` set the gp3 root volume. Null
(the default) gives the tested Firecracker values, 6000 IOPS and 500 MiB/s, and
3000 and 125 for the pod runtime. The AL2023 root filesystem is XFS with
reflink, so no extra disk is needed.

Node requirements:

| Item | Allowed | Blocked |
|---|---|---|
| Nested virtualization | Intel `c8i`, `m8i`, `r8i` and their `-flex` types | `m7i` and older Intel (no nested virtualization or slow page faults), Graviton (`g`), AMD (`a`) |
| Metal | Intel `.metal` types, such as `m7i.metal-24xl` | Graviton and AMD `.metal`, `a1.metal`, `mac*.metal` |
| AMI | AL2023 (module default `AL2023_x86_64_STANDARD`). Use an AMI release with kernel 6.18, the tested host kernel. | — |
| Capacity | On-demand | Spot |
| `vm.max_map_count` | `1048576` or more (set by the module) | The AL2023 default `524288` |

With `"firecracker"`, the module refuses a blocked type, and a group that
mixes `.metal` and nested virtualization types. With `"auto"`, these groups get
the pod runtime.

## Workflow tips
- First apply can be infra-only; once EKS is active, install the Helm chart.
- Use Terraform workspaces to create isolated environments; the `onyx` module automatically includes the workspace in resource names.

## Security
- Database and Redis connection outputs are marked sensitive. Handle them carefully.
- When using IRSA, avoid storing long-lived S3 credentials in secrets.
