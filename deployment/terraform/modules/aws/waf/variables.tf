variable "name" {
  type        = string
  description = "Name prefix for WAF resources"
}

variable "tags" {
  type        = map(string)
  description = "Tags to apply to all WAF resources"
  default     = {}
}

variable "allowed_ip_cidrs" {
  type        = list(string)
  description = "Optional IPv4 CIDR ranges allowed to reach the application. Leave empty to disable IP allowlisting."
  default     = []
}

variable "blocked_ip_cidrs" {
  type        = list(string)
  description = "Optional IPv4 CIDR ranges blocked before any other rule, including addresses on the allowlist. Leave empty to disable IP blocklisting."
  default     = []

  validation {
    condition     = alltrue([for c in var.blocked_ip_cidrs : can(cidrnetmask(c))])
    error_message = "Each blocked_ip_cidrs entry must be an IPv4 CIDR range, for example 203.0.113.0/24."
  }
}

variable "common_rule_set_count_rules" {
  type        = list(string)
  description = "Subrules within AWSManagedRulesCommonRuleSet to override to COUNT instead of BLOCK. SizeRestrictions_QUERYSTRING here counts long query strings on every path."
  default     = []
}

variable "rate_limit_requests_per_5_minutes" {
  type        = number
  description = "Rate limit for requests per 5 minutes per IP address"
  default     = 2000
}

variable "api_rate_limit_requests_per_5_minutes" {
  type        = number
  description = "Rate limit for API requests per 5 minutes per IP address"
  default     = 1000
}

variable "rate_limit_exempt_ip_cidrs" {
  type        = list(string)
  description = "Optional IPv4 CIDR ranges exempt from rate limiting rules. Typically office/VPN IPs sharing a single NAT."
  default     = []
}

variable "anonymous_ip_list_count_only" {
  type        = bool
  description = "If true, set AWSManagedRulesAnonymousIpList to COUNT instead of BLOCK."
  default     = false
}

variable "geo_restriction_countries" {
  type        = list(string)
  description = "List of country codes to block. Leave empty to disable geo restrictions"
  default     = []
}

variable "enable_logging" {
  type        = bool
  description = "Enable WAF logging to S3"
  default     = true
}

variable "log_retention_days" {
  type        = number
  description = "Number of days to retain WAF logs. Default 400 = 12 months + 30-day buffer for the common twelve-month log-retention control."
  default     = 400
}
