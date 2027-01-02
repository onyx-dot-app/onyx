variable "vpc_name" {
  type        = string
  description = "The name of the VPC"
  default     = "onyx-vpc"
}

variable "cidr_block" {
  type        = string
  description = "The CIDR block for the VPC"
  default     = "10.0.0.0/16"
}

variable "private_subnets" {
  type        = list(string)
  description = "The private subnets for the VPC"
  default     = ["10.0.0.0/21", "10.0.8.0/21", "10.0.16.0/21", "10.0.24.0/21", "10.0.32.0/21"]
}

variable "public_subnets" {
  type        = list(string)
  description = "The public subnets for the VPC"
  default     = ["10.0.40.0/21", "10.0.48.0/21", "10.0.56.0/21"]
}

variable "tags" {
  type        = map(string)
  description = "Tags to apply to all VPC-related resources"
  default     = {}
}

variable "create_s3_vpc_endpoint" {
  type        = bool
  description = "Whether to create a gateway VPC endpoint for S3"
  default     = true
}

variable "single_nat_gateway" {
  type        = bool
  description = "Route all private subnets through one NAT gateway. Cheaper, but the NAT becomes a single-AZ dependency. False provisions one per AZ."
  default     = false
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

variable "manage_default_network_acl" {
  type        = bool
  description = "Adopt the VPC default network ACL and set its rules from default_network_acl_ingress and default_network_acl_egress. The subnets use the default network ACL."
  default     = true
}

# The defaults below are the upstream terraform-aws-modules/vpc defaults: allow
# all traffic. To block a range, add a deny rule with a lower rule_no than 100
# and keep the allow rules.
variable "default_network_acl_ingress" {
  type        = list(map(string))
  description = "Ingress rules of the default network ACL. Each map takes rule_no, action, from_port, to_port, protocol, and cidr_block or ipv6_cidr_block. A list that leaves out the allow rules blocks all other inbound traffic."
  default = [
    {
      rule_no    = 100
      action     = "allow"
      from_port  = 0
      to_port    = 0
      protocol   = "-1"
      cidr_block = "0.0.0.0/0"
    },
    {
      rule_no         = 101
      action          = "allow"
      from_port       = 0
      to_port         = 0
      protocol        = "-1"
      ipv6_cidr_block = "::/0"
    },
  ]
}

variable "default_network_acl_egress" {
  type        = list(map(string))
  description = "Egress rules of the default network ACL, in the same form as default_network_acl_ingress."
  default = [
    {
      rule_no    = 100
      action     = "allow"
      from_port  = 0
      to_port    = 0
      protocol   = "-1"
      cidr_block = "0.0.0.0/0"
    },
    {
      rule_no         = 101
      action          = "allow"
      from_port       = 0
      to_port         = 0
      protocol        = "-1"
      ipv6_cidr_block = "::/0"
    },
  ]
}
