# Plans the module against a mocked provider, so these run without an AWS
# account or credentials. Run with `terraform test` from the module directory.

mock_provider "aws" {}

variables {
  name                        = "onyx"
  allowed_ip_cidrs            = ["203.0.113.0/24"]
  common_rule_set_count_rules = ["SizeRestrictions_BODY"]
}

run "defaults_keep_the_query_string_limit_in_the_managed_group" {
  command = plan

  assert {
    condition     = !contains([for r in aws_wafv2_web_acl.main.rule : r.name], "BlockOversizedQueryStrings")
    error_message = "No query string rule should exist without exempt paths."
  }

  assert {
    condition     = [for o in one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "AWSManagedRulesCommonRuleSet"]).statement).managed_rule_group_statement).rule_action_override : o.name] == ["SizeRestrictions_BODY"]
    error_message = "Only the configured subrules should be set to COUNT."
  }

  assert {
    condition     = { for r in aws_wafv2_web_acl.main.rule : r.name => r.priority } == { BlockRequestsOutsideAllowedIPs = 1, AWSManagedRulesCommonRuleSet = 2, AWSManagedRulesKnownBadInputsRuleSet = 3, RateLimitRule = 4, APIRateLimitRule = 6, AWSManagedRulesSQLiRuleSet = 7, AWSManagedRulesAnonymousIpList = 8 }
    error_message = "The rule priorities must not change without exempt paths."
  }
}

run "exempt_paths_skip_only_the_query_string_limit" {
  command = plan

  variables {
    query_string_size_exempt_paths = ["/mcp/oauth/callback"]
  }

  assert {
    condition     = [for o in one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "AWSManagedRulesCommonRuleSet"]).statement).managed_rule_group_statement).rule_action_override : o.name] == ["SizeRestrictions_BODY", "SizeRestrictions_QUERYSTRING"]
    error_message = "The managed query string subrule should be set to COUNT."
  }

  assert {
    condition     = one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "BlockOversizedQueryStrings"]).statement).and_statement).statement[0].label_match_statement[0].key == "awswaf:managed:aws:core-rule-set:SizeRestrictions_QueryString"
    error_message = "The rule should block requests that carry the managed query string label."
  }

  assert {
    condition     = one(one(one(one(one(one([for r in aws_wafv2_web_acl.main.rule : r if r.name == "BlockOversizedQueryStrings"]).statement).and_statement).statement[1].not_statement).statement).byte_match_statement).search_string == "/mcp/oauth/callback"
    error_message = "The rule should skip the exempt path."
  }

  assert {
    condition     = { for r in aws_wafv2_web_acl.main.rule : r.name => r.priority } == { BlockRequestsOutsideAllowedIPs = 1, AWSManagedRulesCommonRuleSet = 2, BlockOversizedQueryStrings = 3, AWSManagedRulesKnownBadInputsRuleSet = 4, RateLimitRule = 5, APIRateLimitRule = 7, AWSManagedRulesSQLiRuleSet = 8, AWSManagedRulesAnonymousIpList = 9 }
    error_message = "The query string rule should run right after the managed group."
  }
}
