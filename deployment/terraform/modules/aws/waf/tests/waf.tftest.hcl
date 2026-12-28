# Plans the module against a mocked provider, so these run without an AWS
# account or credentials. Run with `terraform test` from the module directory.

mock_provider "aws" {}

variables {
  name                        = "onyx"
  allowed_ip_cidrs            = ["203.0.113.0/24"]
  common_rule_set_count_rules = ["SizeRestrictions_BODY"]
}

run "defaults_block_long_query_strings_except_on_the_oauth_callback" {
  command = plan

  assert {
    condition     = [for o in one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "AWSManagedRulesCommonRuleSet"]).statement).managed_rule_group_statement).rule_action_override : o.name] == ["SizeRestrictions_BODY", "SizeRestrictions_QUERYSTRING"]
    error_message = "The managed query string subrule should only count, so the label rule can enforce it."
  }

  assert {
    condition     = one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "BlockOversizedQueryStrings"]).statement).and_statement).statement[0].label_match_statement[0].key == "awswaf:managed:aws:core-rule-set:SizeRestrictions_QueryString"
    error_message = "The rule should block requests that carry the managed query string label."
  }

  assert {
    condition     = one(one(one(one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "BlockOversizedQueryStrings"]).statement).and_statement).statement[1].not_statement).statement).byte_match_statement).search_string == "/mcp/oauth/callback"
    error_message = "The rule should skip the OAuth callback path."
  }

  assert {
    condition     = { for r in aws_wafv2_web_acl.main.rule : r.name => r.priority } == { BlockRequestsOutsideAllowedIPs = 1, AWSManagedRulesCommonRuleSet = 2, BlockOversizedQueryStrings = 3, AWSManagedRulesKnownBadInputsRuleSet = 4, RateLimitRule = 5, APIRateLimitRule = 7, AWSManagedRulesSQLiRuleSet = 8, AWSManagedRulesAnonymousIpList = 9 }
    error_message = "The query string rule should run right after the managed group."
  }
}

run "a_counted_query_string_subrule_stays_counted_on_every_path" {
  command = plan

  variables {
    common_rule_set_count_rules = ["SizeRestrictions_QUERYSTRING", "SizeRestrictions_BODY"]
  }

  assert {
    condition     = [for o in one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "AWSManagedRulesCommonRuleSet"]).statement).managed_rule_group_statement).rule_action_override : o.name] == ["SizeRestrictions_QUERYSTRING", "SizeRestrictions_BODY"]
    error_message = "The configured subrules should be set to COUNT once each."
  }

  assert {
    condition     = { for r in aws_wafv2_web_acl.main.rule : r.name => r.priority } == { BlockRequestsOutsideAllowedIPs = 1, AWSManagedRulesCommonRuleSet = 2, AWSManagedRulesKnownBadInputsRuleSet = 3, RateLimitRule = 4, APIRateLimitRule = 6, AWSManagedRulesSQLiRuleSet = 7, AWSManagedRulesAnonymousIpList = 8 }
    error_message = "No label rule should block what the deployment counts."
  }
}

run "blocked_ranges_run_first_without_renumbering_other_rules" {
  command = plan

  variables {
    blocked_ip_cidrs = ["198.51.100.7/32", "192.0.2.0/24"]
  }

  assert {
    condition     = aws_wafv2_ip_set.blocked_ips[0].addresses == toset(["198.51.100.7/32", "192.0.2.0/24"])
    error_message = "The blocklist IP set should hold the blocked ranges."
  }

  assert {
    condition     = one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "BlockRequestsFromBlockedIPs"]).priority == 0
    error_message = "The blocklist rule should run before every other rule."
  }

  assert {
    condition     = length(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "BlockRequestsFromBlockedIPs"]).action).block) == 1
    error_message = "The blocklist rule should block."
  }

  assert {
    condition     = { for r in aws_wafv2_web_acl.main.rule : r.name => r.priority if r.name != "BlockRequestsFromBlockedIPs" } == { BlockRequestsOutsideAllowedIPs = 1, AWSManagedRulesCommonRuleSet = 2, BlockOversizedQueryStrings = 3, AWSManagedRulesKnownBadInputsRuleSet = 4, RateLimitRule = 5, APIRateLimitRule = 7, AWSManagedRulesSQLiRuleSet = 8, AWSManagedRulesAnonymousIpList = 9 }
    error_message = "Adding the blocklist should not renumber the other rules."
  }
}

run "no_blocklist_by_default" {
  command = plan

  variables {
    allowed_ip_cidrs = []
  }

  assert {
    condition     = length(aws_wafv2_ip_set.blocked_ips) == 0 && length([for r in aws_wafv2_web_acl.main.rule : r if r.name == "BlockRequestsFromBlockedIPs"]) == 0
    error_message = "An empty blocked_ip_cidrs should add no IP set and no rule."
  }

  assert {
    condition     = !contains([for r in aws_wafv2_web_acl.main.rule : r.priority], 0)
    error_message = "Priority 0 must stay free without the allowlist, for the blocklist rule."
  }
}
