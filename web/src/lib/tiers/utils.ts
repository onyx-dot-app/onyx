import { Tier } from "@/lib/tiers/types";

export const TIER_RANK: Record<Tier, number> = {
  [Tier.COMMUNITY]: 0,
  [Tier.ENTERPRISE]: 1,
};

export const LLM_GATEWAY_MIN_TIER = Tier.ENTERPRISE;

// An API server of an older version, live beside this app during a deploy,
// still sends the plan that became Enterprise.
const LEGACY_ENTERPRISE_TIER = "business";

/** A tier from the API as a tier this app knows, or undefined. */
export function toKnownTier(
  value: string | undefined | null
): Tier | undefined {
  if (value === LEGACY_ENTERPRISE_TIER) return Tier.ENTERPRISE;
  return Object.values(Tier).find((tier) => tier === value);
}

/** False when either tier is unknown, so an unknown value unlocks nothing. */
export function tierAtLeast(
  current: Tier | undefined,
  required: Tier
): boolean {
  const currentTier = toKnownTier(current);
  const requiredTier = toKnownTier(required);
  if (currentTier === undefined || requiredTier === undefined) return false;
  return TIER_RANK[currentTier] >= TIER_RANK[requiredTier];
}
