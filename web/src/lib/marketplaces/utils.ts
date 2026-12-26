import type {
  MarketplaceDefaultPolicy,
  MarketplaceEntryStatus,
  MarketplaceSummary,
  MarketplaceSyncState,
} from "@/lib/marketplaces/types";
import type { OrganizationLibraryDefaultPolicy } from "@/lib/skills/types";

export const MARKETPLACE_DEFAULT_POLICIES = [
  "AVAILABLE",
  "DEFAULT",
  "REQUIRED",
  "NOT_AVAILABLE",
] as const satisfies readonly MarketplaceDefaultPolicy[];

/** The Organization library takes no REQUIRED default: that would force
 * every published skill and plugin on each member. */
export const ORGANIZATION_LIBRARY_POLICIES = [
  "AVAILABLE",
  "DEFAULT",
  "NOT_AVAILABLE",
] as const satisfies readonly OrganizationLibraryDefaultPolicy[];

export function isMarketplaceDefaultPolicy(
  value: string
): value is MarketplaceDefaultPolicy {
  return MARKETPLACE_DEFAULT_POLICIES.some((policy) => policy === value);
}

export function marketplaceSyncState(
  marketplace: MarketplaceSummary
): MarketplaceSyncState {
  if (marketplace.syncing) return "syncing";
  if (marketplace.last_error) return "failed";
  if (marketplace.last_synced_at === null) return "not_synced";
  return "synced";
}

export function marketplaceSource(marketplace: MarketplaceSummary): string {
  return [
    marketplace.repository,
    marketplace.folder ? `/${marketplace.folder}` : "",
    marketplace.ref ? `@${marketplace.ref}` : "",
  ].join("");
}

/** Ready first, then checked during sync, then blocked, then not supported;
 * by key inside each. */
const STATUS_ORDER: Record<MarketplaceEntryStatus, number> = {
  ok: 0,
  checked_during_sync: 1,
  blocked: 2,
  not_supported: 3,
};

export function sortMarketplaceEntries<
  T extends { key: string; status: MarketplaceEntryStatus },
>(entries: readonly T[], locale: string): T[] {
  return [...entries].sort(
    (a, b) =>
      STATUS_ORDER[a.status] - STATUS_ORDER[b.status] ||
      a.key.localeCompare(b.key, locale)
  );
}
