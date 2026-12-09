"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR, { mutate } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { PlaygroundCaps } from "@/lib/playground/caps";
import { markdown } from "@opal/utils";
import type { RichStr } from "@opal/types";
import { CONTACT_SALES_URL } from "@/lib/constants";
import {
  PLAYGROUND_FEATURE_REASON,
  PlaygroundRestrictionReason,
  type PlaygroundRestrictedFeature,
} from "@/lib/playground/types";
import { useSettings } from "@/lib/settings/hooks";

/** The features the playground restricts. Empty off the playground. */
export function usePlaygroundRestrictions(): ReadonlySet<PlaygroundRestrictedFeature> {
  const { playground_restrictions } = useSettings();
  return useMemo(
    () => new Set(playground_restrictions ?? []),
    [playground_restrictions]
  );
}

export interface PlaygroundRestriction {
  /**
   * True once the core settings have arrived, so `restricted` is an answer.
   * False while they load and while the request fails and retries.
   */
  known: boolean;
  /** True when the feature is restricted on this deployment. */
  restricted: boolean;
  /** Why, which picks the description. Absent for a surface without a feature key. */
  reason: PlaygroundRestrictionReason | undefined;
  title: string;
  description: RichStr;
  tooltip: string;
}

/**
 * Whether `featureKey` is restricted here, with the copy every restricted
 * surface shows: a short title, the one-line reason for that feature with the
 * sales link, and a tooltip for a disabled control.
 *
 *   const { restricted, description } = usePlaygroundRestriction(PlaygroundRestrictedFeature.SSO);
 *
 * Pass `undefined` for a surface without a feature key: it is never restricted.
 */
export function usePlaygroundRestriction(
  featureKey: PlaygroundRestrictedFeature | undefined
): PlaygroundRestriction {
  const t = useTranslations("common.playground");
  const { playground_restrictions } = useSettings();
  const restrictions = usePlaygroundRestrictions();
  // The server always sends the list, so its absence means the core settings
  // have not arrived: still loading, or failed and retrying. The branding
  // request does not change this, unlike the settings hook's own flags.
  const known = playground_restrictions !== undefined;
  const restricted = featureKey !== undefined && restrictions.has(featureKey);
  const reason =
    featureKey !== undefined
      ? PLAYGROUND_FEATURE_REASON[featureKey]
      : undefined;
  return useMemo(() => {
    const args = { salesUrl: CONTACT_SALES_URL };
    // Literal keys, so the message ids stay statically checkable.
    let description: string;
    switch (reason) {
      case PlaygroundRestrictionReason.OWN_KEYS:
        description = t("restricted.ownKeys.description", args);
        break;
      case PlaygroundRestrictionReason.SWITCHED_OFF:
        description = t("restricted.switchedOff.description", args);
        break;
      case PlaygroundRestrictionReason.OWN_BUDGETS:
        description = t("restricted.ownBudgets.description", args);
        break;
      default:
        description = t("restricted.enterprise.description", args);
    }
    return {
      known,
      restricted,
      reason,
      title: t("restricted.title"),
      description: markdown(description),
      tooltip: t("restricted.tooltip"),
    };
  }, [known, restricted, reason, t]);
}

/** The playground's caps for this tenant, of the kinds the user manages:
 * connectors, MCP servers and custom APIs. One request, shared by every page
 * that shows them. Fetched on the playground only; off it, `caps` is empty,
 * nothing is loading and nothing is capped. */
export function usePlaygroundCaps(): {
  caps: PlaygroundCaps;
  isLoading: boolean;
} {
  const { is_playground } = useSettings();
  const { data, isLoading } = useSWR<PlaygroundCaps>(
    is_playground ? SWR_KEYS.playgroundCaps : null,
    errorHandlingFetcher
  );
  return { caps: data ?? {}, isLoading: Boolean(is_playground) && isLoading };
}

/** Re-read the caps after a connector or an integration is added or
 * removed. */
export async function refreshPlaygroundCaps(): Promise<void> {
  await mutate(SWR_KEYS.playgroundCaps);
}
