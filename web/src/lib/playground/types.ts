/**
 * A feature the playground (the free trial) can restrict. Mirrors
 * `PlaygroundRestrictedFeature` in `backend/onyx/server/playground.py`, and
 * the values are what `/settings` sends in `playground_restrictions`. The list
 * there is what is restricted today; it is empty off the playground.
 */
export enum PlaygroundRestrictedFeature {
  LLM_PROVIDERS = "llm_providers",
  SSO = "sso",
  SCIM = "scim",
  WHITELABEL = "whitelabel",
  HOOKS = "hooks",
  LOG_EXPORT = "log_export",
  STANDARD_ANSWERS = "standard_answers",
  SPENDING_LIMITS = "spending_limits",
  ANONYMOUS_ACCESS = "anonymous_access",
  LLM_GATEWAY = "llm_gateway",
  SERVICE_ACCOUNT_KEYS = "service_account_keys",
  EMBEDDING = "embedding",
  /** The web connector's recursive crawl mode; single page and sitemap stay. */
  RECURSIVE_CRAWL = "recursive_crawl",
}

/** Why a feature is restricted: picks the one line the notice shows. */
export enum PlaygroundRestrictionReason {
  /** The playground runs on our model keys so the user can try the features. */
  OWN_KEYS = "own_keys",
  /** An Enterprise feature, shown but not configurable on the trial. */
  ENTERPRISE = "enterprise",
  /** Simply switched off on the trial. */
  SWITCHED_OFF = "switched_off",
  /** Onyx sets the playground's limits; budgets are the workspace's own. */
  OWN_BUDGETS = "own_budgets",
}

/**
 * The reason for each feature. A new feature must be listed here, or the
 * build fails.
 */
export const PLAYGROUND_FEATURE_REASON: Record<
  PlaygroundRestrictedFeature,
  PlaygroundRestrictionReason
> = {
  [PlaygroundRestrictedFeature.LLM_PROVIDERS]:
    PlaygroundRestrictionReason.OWN_KEYS,
  [PlaygroundRestrictedFeature.SSO]: PlaygroundRestrictionReason.ENTERPRISE,
  [PlaygroundRestrictedFeature.SCIM]: PlaygroundRestrictionReason.ENTERPRISE,
  [PlaygroundRestrictedFeature.WHITELABEL]:
    PlaygroundRestrictionReason.ENTERPRISE,
  [PlaygroundRestrictedFeature.HOOKS]: PlaygroundRestrictionReason.ENTERPRISE,
  [PlaygroundRestrictedFeature.LOG_EXPORT]:
    PlaygroundRestrictionReason.ENTERPRISE,
  [PlaygroundRestrictedFeature.STANDARD_ANSWERS]:
    PlaygroundRestrictionReason.ENTERPRISE,
  [PlaygroundRestrictedFeature.SPENDING_LIMITS]:
    PlaygroundRestrictionReason.OWN_BUDGETS,
  [PlaygroundRestrictedFeature.ANONYMOUS_ACCESS]:
    PlaygroundRestrictionReason.SWITCHED_OFF,
  [PlaygroundRestrictedFeature.LLM_GATEWAY]:
    PlaygroundRestrictionReason.SWITCHED_OFF,
  [PlaygroundRestrictedFeature.SERVICE_ACCOUNT_KEYS]:
    PlaygroundRestrictionReason.SWITCHED_OFF,
  [PlaygroundRestrictedFeature.EMBEDDING]: PlaygroundRestrictionReason.OWN_KEYS,
  [PlaygroundRestrictedFeature.RECURSIVE_CRAWL]:
    PlaygroundRestrictionReason.SWITCHED_OFF,
};
