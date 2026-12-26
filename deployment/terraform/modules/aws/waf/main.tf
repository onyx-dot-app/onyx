locals {
  name                      = var.name
  tags                      = var.tags
  ip_allowlist_enabled      = length(var.allowed_ip_cidrs) > 0
  ip_blocklist_enabled      = length(var.blocked_ip_cidrs) > 0
  rate_limit_exempt_enabled = length(var.rate_limit_exempt_ip_cidrs) > 0
  managed_rule_priority     = local.ip_allowlist_enabled ? 1 : 0

  # The managed 2 KB query string limit only counts and labels. BlockOversizedQueryStrings
  # enforces it on every path except the OAuth callback, where providers such as Google
  # return every granted scope. A deployment that already counts the subrule keeps it counted.
  oversized_query_string_rule_enabled = !contains(var.common_rule_set_count_rules, "SizeRestrictions_QUERYSTRING")
  common_rule_set_count_rules         = distinct(concat(var.common_rule_set_count_rules, ["SizeRestrictions_QUERYSTRING"]))
  post_common_rule_set_priority       = local.managed_rule_priority + (local.oversized_query_string_rule_enabled ? 1 : 0)
}

resource "aws_wafv2_ip_set" "allowed_ips" {
  count = local.ip_allowlist_enabled ? 1 : 0

  name               = "${local.name}-allowed-ips"
  description        = "IP allowlist for ${local.name}"
  scope              = "REGIONAL"
  ip_address_version = "IPV4"
  addresses          = var.allowed_ip_cidrs

  tags = local.tags
}

resource "aws_wafv2_ip_set" "blocked_ips" {
  count = local.ip_blocklist_enabled ? 1 : 0

  name               = "${local.name}-blocked-ips"
  description        = "IP blocklist for ${local.name}"
  scope              = "REGIONAL"
  ip_address_version = "IPV4"
  addresses          = var.blocked_ip_cidrs

  tags = local.tags
}

resource "aws_wafv2_ip_set" "rate_limit_exempt_ips" {
  count = local.rate_limit_exempt_enabled ? 1 : 0

  name               = "${local.name}-rate-limit-exempt-ips"
  description        = "IPs exempt from rate limiting for ${local.name}"
  scope              = "REGIONAL"
  ip_address_version = "IPV4"
  addresses          = var.rate_limit_exempt_ip_cidrs

  tags = local.tags
}

resource "aws_wafv2_web_acl" "main" {
  name        = "${local.name}-web-acl"
  description = "WAF Web ACL for ${local.name}"
  scope       = "REGIONAL"

  default_action {
    allow {}
  }

  # Priority 0 is free in every configuration, so the blocklist runs first,
  # before the allowlist, and adding it does not renumber the other rules.
  dynamic "rule" {
    for_each = local.ip_blocklist_enabled ? [1] : []
    content {
      name     = "BlockRequestsFromBlockedIPs"
      priority = 0

      action {
        block {}
      }

      statement {
        ip_set_reference_statement {
          arn = aws_wafv2_ip_set.blocked_ips[0].arn
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "BlockRequestsFromBlockedIPsMetric"
        sampled_requests_enabled   = true
      }
    }
  }

  dynamic "rule" {
    for_each = local.ip_allowlist_enabled ? [1] : []
    content {
      name     = "BlockRequestsOutsideAllowedIPs"
      priority = 1

      action {
        block {}
      }

      statement {
        not_statement {
          statement {
            ip_set_reference_statement {
              arn = aws_wafv2_ip_set.allowed_ips[0].arn
            }
          }
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "BlockRequestsOutsideAllowedIPsMetric"
        sampled_requests_enabled   = true
      }
    }
  }

  rule {
    name     = "AWSManagedRulesCommonRuleSet"
    priority = 1 + local.managed_rule_priority

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesCommonRuleSet"
        vendor_name = "AWS"

        dynamic "rule_action_override" {
          for_each = local.common_rule_set_count_rules
          content {
            name = rule_action_override.value
            action_to_use {
              count {}
            }
          }
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesCommonRuleSetMetric"
      sampled_requests_enabled   = true
    }
  }

  dynamic "rule" {
    for_each = local.oversized_query_string_rule_enabled ? [1] : []
    content {
      name     = "BlockOversizedQueryStrings"
      priority = 2 + local.managed_rule_priority

      action {
        block {}
      }

      statement {
        and_statement {
          statement {
            label_match_statement {
              scope = "LABEL"
              key   = "awswaf:managed:aws:core-rule-set:SizeRestrictions_QueryString"
            }
          }

          statement {
            not_statement {
              statement {
                byte_match_statement {
                  search_string         = "/mcp/oauth/callback"
                  positional_constraint = "EXACTLY"

                  field_to_match {
                    uri_path {}
                  }

                  text_transformation {
                    priority = 0
                    type     = "NONE"
                  }
                }
              }
            }
          }
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "BlockOversizedQueryStringsMetric"
        sampled_requests_enabled   = true
      }
    }
  }

  rule {
    name     = "AWSManagedRulesKnownBadInputsRuleSet"
    priority = 2 + local.post_common_rule_set_priority

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesKnownBadInputsRuleSet"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesKnownBadInputsRuleSetMetric"
      sampled_requests_enabled   = true
    }
  }

  # Rate Limiting Rule
  rule {
    name     = "RateLimitRule"
    priority = 3 + local.post_common_rule_set_priority

    action {
      block {}
    }

    statement {
      rate_based_statement {
        limit              = var.rate_limit_requests_per_5_minutes
        aggregate_key_type = "IP"

        dynamic "scope_down_statement" {
          for_each = local.rate_limit_exempt_enabled ? [1] : []
          content {
            not_statement {
              statement {
                ip_set_reference_statement {
                  arn = aws_wafv2_ip_set.rate_limit_exempt_ips[0].arn
                }
              }
            }
          }
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "RateLimitRuleMetric"
      sampled_requests_enabled   = true
    }
  }

  dynamic "rule" {
    for_each = length(var.geo_restriction_countries) > 0 ? [1] : []
    content {
      name     = "GeoRestrictionRule"
      priority = 4 + local.post_common_rule_set_priority

      action {
        block {}
      }

      statement {
        geo_match_statement {
          country_codes = var.geo_restriction_countries
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "GeoRestrictionRuleMetric"
        sampled_requests_enabled   = true
      }
    }
  }

  # IP Rate Limiting
  rule {
    name     = "APIRateLimitRule"
    priority = 5 + local.post_common_rule_set_priority

    action {
      block {}
    }

    statement {
      rate_based_statement {
        limit              = var.api_rate_limit_requests_per_5_minutes
        aggregate_key_type = "IP"

        dynamic "scope_down_statement" {
          for_each = local.rate_limit_exempt_enabled ? [1] : []
          content {
            not_statement {
              statement {
                ip_set_reference_statement {
                  arn = aws_wafv2_ip_set.rate_limit_exempt_ips[0].arn
                }
              }
            }
          }
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "APIRateLimitRuleMetric"
      sampled_requests_enabled   = true
    }
  }

  # SQL Injection Protection
  rule {
    name     = "AWSManagedRulesSQLiRuleSet"
    priority = 6 + local.post_common_rule_set_priority

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesSQLiRuleSet"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesSQLiRuleSetMetric"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedRulesAnonymousIpList"
    priority = 7 + local.post_common_rule_set_priority

    dynamic "override_action" {
      for_each = var.anonymous_ip_list_count_only ? [1] : []
      content {
        count {}
      }
    }

    dynamic "override_action" {
      for_each = var.anonymous_ip_list_count_only ? [] : [1]
      content {
        none {}
      }
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesAnonymousIpList"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesAnonymousIpListMetric"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "${local.name}WebACLMetric"
    sampled_requests_enabled   = true
  }

  tags = local.tags
}

resource "aws_cloudwatch_log_group" "waf_logs" {
  count             = var.enable_logging ? 1 : 0
  name              = "/aws/waf/${local.name}"
  retention_in_days = var.log_retention_days

  tags = local.tags
}
