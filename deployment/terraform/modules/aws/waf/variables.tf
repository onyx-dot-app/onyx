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

variable "common_rule_set_count_rules" {
  type        = list(string)
  description = "Subrules within AWSManagedRulesCommonRuleSet to override to COUNT instead of BLOCK. SizeRestrictions_QUERYSTRING here counts long query strings on every path."
  default     = []
}

variable "query_string_size_exempt_paths" {
  type        = list(string)
  description = "URI paths, matched exactly, that skip the 2 KB query string limit of AWSManagedRulesCommonRuleSet (SizeRestrictions_QUERYSTRING). All other paths keep the limit. Example: an OAuth callback whose provider returns a long scope list."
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
