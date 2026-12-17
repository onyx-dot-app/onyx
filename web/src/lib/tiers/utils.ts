import { Tier } from "@/lib/tiers/types";

export const TIER_RANK: Record<Tier, number> = {
  [Tier.COMMUNITY]: 0,
  [Tier.ENTERPRISE]: 1,
};

export const LLM_GATEWAY_MIN_TIER = Tier.ENTERPRISE;

export function tierAtLeast(
  current: Tier | undefined,
  required: Tier
): boolean {
  if (current === undefined) return false;
  return TIER_RANK[current] >= TIER_RANK[required];
}
