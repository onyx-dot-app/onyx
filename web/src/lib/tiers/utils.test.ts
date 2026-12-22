import { Tier } from "@/lib/tiers/types";
import {
  LLM_GATEWAY_MIN_TIER,
  tierAtLeast,
  toKnownTier,
} from "@/lib/tiers/utils";

// The API types the tier as `Tier`, but a server of another version can send
// a value this app does not list.
const LEGACY_TIER = "business" as Tier;
const UNKNOWN_TIER = "platinum" as Tier;

describe("LLM Gateway tier", () => {
  it("allows Enterprise, but not Community", () => {
    expect(LLM_GATEWAY_MIN_TIER).toBe(Tier.ENTERPRISE);
    expect(tierAtLeast(Tier.COMMUNITY, LLM_GATEWAY_MIN_TIER)).toBe(false);
    expect(tierAtLeast(Tier.ENTERPRISE, LLM_GATEWAY_MIN_TIER)).toBe(true);
  });
});

describe("a tier from a server of another version", () => {
  it("reads the legacy paid tier as Enterprise", () => {
    expect(toKnownTier(LEGACY_TIER)).toBe(Tier.ENTERPRISE);
    expect(tierAtLeast(LEGACY_TIER, Tier.ENTERPRISE)).toBe(true);
  });

  it("offers Enterprise a scope whose minimum is the legacy paid tier", () => {
    expect(tierAtLeast(Tier.ENTERPRISE, LEGACY_TIER)).toBe(true);
    expect(tierAtLeast(Tier.COMMUNITY, LEGACY_TIER)).toBe(false);
  });

  it("unlocks nothing for an unknown tier", () => {
    expect(toKnownTier(UNKNOWN_TIER)).toBeUndefined();
    expect(tierAtLeast(UNKNOWN_TIER, Tier.COMMUNITY)).toBe(false);
    expect(tierAtLeast(Tier.ENTERPRISE, UNKNOWN_TIER)).toBe(false);
    expect(tierAtLeast(undefined, Tier.COMMUNITY)).toBe(false);
  });
});
