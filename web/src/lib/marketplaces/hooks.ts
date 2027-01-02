"use client";

import { isFixtureId } from "@/lib/dev/fixtureIds";
import { pendingExample, useSeedRows, useSeeds } from "@/lib/dev/hooks";
import { useEffect, useRef } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { toast } from "@opal/layouts";
import {
  errorHandlingFetcher,
  FetchError,
  fetchErrorDetail,
  skipRetryOnAuthError,
} from "@/lib/fetcher";
import type {
  MarketplaceDetail,
  MarketplaceList,
  MarketplaceReasonCode,
  MarketplaceScope,
  MarketplaceSummary,
} from "@/lib/marketplaces/types";
import { marketplaceSyncState } from "@/lib/marketplaces/utils";
import type { PluginUnusedPart } from "@/lib/plugins/types";
import { useRefreshPluginLists } from "@/lib/skills/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

const POLL_MS = 3000;

function syncKey(marketplace: MarketplaceSummary): string {
  return [
    marketplace.last_synced_at,
    marketplace.last_synced_revision,
    marketplace.plugin_count,
  ].join("|");
}

/** A marketplace's shown name: its name, and "(personal)" for the user's own
 * marketplace, since one can share a name with a company marketplace. Takes
 * a marketplace of the list (`scope`) or of a skill (`personal`). */
export function useMarketplaceTitle(): (
  marketplace: { name: string } & (
    | { scope: MarketplaceScope }
    | { personal: boolean }
  )
) => string {
  const t = useTranslations("customize.catalog");
  return (marketplace) =>
    t("marketplace", {
      name: marketplace.name,
      scope: (
        "personal" in marketplace
          ? marketplace.personal
          : marketplace.scope === "personal"
      )
        ? "personal"
        : "company",
    });
}

/** The marketplace lists whose change already refreshed the plugins. */
const refreshedFor = new WeakSet<MarketplaceList>();

export function useMarketplaces(enabled = true) {
  const examples = useSeeds().marketplaces;
  const refreshPluginLists = useRefreshPluginLists();
  const { data, error, isLoading, mutate } = useSWR<MarketplaceList, Error>(
    enabled ? SWR_KEYS.marketplaces : null,
    errorHandlingFetcher,
    {
      refreshInterval: (latest) =>
        latest?.marketplaces.some(
          (row) => marketplaceSyncState(row) === "syncing"
        )
          ? POLL_MS
          : 0,
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  const seen = useRef<Map<string, string> | null>(null);
  useEffect(() => {
    if (!data) return;
    const next = new Map(
      data.marketplaces.map((row) => [row.id, syncKey(row)])
    );
    const before = seen.current;
    seen.current = next;
    // Every subscriber gets the same list, and one refresh serves them all.
    if (
      before &&
      !refreshedFor.has(data) &&
      (before.size !== next.size ||
        Array.from(next).some(([id, key]) => before.get(id) !== key))
    ) {
      refreshedFor.add(data);
      refreshPluginLists();
    }
  }, [data, refreshPluginLists]);
  return {
    marketplaces: useSeedRows(
      data?.marketplaces,
      enabled ? examples : undefined
    ),
    error,
    isLoading,
    refresh: mutate,
  };
}

export type MarketplacesState = ReturnType<typeof useMarketplaces>;

/** A dialog can outlive a reset. Never send its example ID to the API. */
export function useMarketplaceExample() {
  const { marketplaceDemo } = useSeeds();
  return (id: string) => {
    if (!isFixtureId(id)) return;
    if (!marketplaceDemo) throw new Error("Marketplace examples are off.");
    return marketplaceDemo;
  };
}

export function useMarketplace(marketplaceId: string | null) {
  const seeds = useSeeds();
  const example = seeds.marketplaces?.find((row) => row.id === marketplaceId);
  const { data, error, isLoading, mutate } = useSWR<MarketplaceDetail, Error>(
    marketplaceId && !isFixtureId(marketplaceId)
      ? SWR_KEYS.marketplace(marketplaceId)
      : null,
    errorHandlingFetcher,
    {
      refreshInterval: (latest) =>
        latest !== undefined &&
        (marketplaceSyncState(latest) === "syncing" ||
          latest.sync_on_push === "waiting")
          ? POLL_MS
          : 0,
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  if (isFixtureId(marketplaceId) && !example) {
    const pending = pendingExample(seeds, marketplaceId);
    return {
      marketplace: undefined,
      error: pending
        ? pending.error
        : new FetchError("Unknown marketplace", 404, null),
      isLoading: pending?.isLoading ?? false,
      refresh: mutate,
    };
  }
  return { marketplace: example ?? data, error, isLoading, refresh: mutate };
}

export function useMarketplaceAdded(): (
  marketplace: MarketplaceDetail
) => void {
  const t = useTranslations("plugins.marketplaces.add");
  const { mutate } = useSWRConfig();
  const refreshPluginLists = useRefreshPluginLists();
  return (marketplace) => {
    toast.success(t("added", { name: marketplace.name }));
    if (isFixtureId(marketplace.id)) return;
    // useMarketplaces refreshes the plugins only on a change after its first
    // response, and that response may already show this sync as finished.
    void mutate(SWR_KEYS.marketplaces).then(refreshPluginLists);
  };
}

export interface MarketplaceCopy {
  /** The translated reason of an entry, else the server's text. */
  entryReason: (entry: {
    reason: string | null;
    reason_code: MarketplaceReasonCode | null;
    unused_parts: PluginUnusedPart[];
  }) => string | null;
  /** A preview, add or sync error: GitHub's limit with its reset time is
   * translated, other errors keep the server's detail. */
  describeError: (error: unknown, fallback: string) => string;
}

export function useMarketplaceCopy(): MarketplaceCopy {
  const t = useTranslations("plugins.marketplaces");
  const partNames = useTranslations("plugins.upload.unusedParts");
  const format = useFormatter();
  return {
    entryReason: (entry) => {
      if (entry.reason_code === null) return entry.reason;
      if (
        entry.reason_code === "skills_and_mcp_only" &&
        entry.unused_parts.length > 0
      )
        return t("reason.unusedParts", {
          parts: format.list(entry.unused_parts.map((part) => partNames(part))),
        });
      return t(`reason.${entry.reason_code}`);
    },
    describeError: (error, fallback) => {
      const info = error instanceof FetchError ? error.info : null;
      if (info?.error_code === "RATE_LIMITED") {
        const resetAt = "reset_at" in info ? info.reset_at : null;
        return typeof resetAt === "string"
          ? t("errors.rateLimitedUntil", {
              time: format.dateTime(new Date(resetAt), { timeStyle: "short" }),
            })
          : t("errors.rateLimited");
      }
      return fetchErrorDetail(error) ?? fallback;
    },
  };
}
