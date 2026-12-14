"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR, { mutate } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { PlaygroundCaps } from "@/lib/playground/caps";
import { markdown } from "@opal/utils";
import type { RichStr } from "@opal/types";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import type { SalesAction } from "@/lib/playground-sales/types";
import { salesHandoffParts, withSalesTail } from "@/lib/playground-sales/utils";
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
  /** Opens the Talk to sales panel, for an admin. */
  action: SalesAction | null;
  tooltip: string;
}

/**
 * Whether `featureKey` is restricted here, with the copy every restricted
 * surface shows: a short title, the one-line reason for that feature with the
 * way to sales, and a tooltip for a disabled control.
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
  const handoff = useSalesHandoff("restricted-feature");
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
    // Literal keys, so the message ids stay statically checkable.
    let reasonLine: string;
    switch (reason) {
      case PlaygroundRestrictionReason.OWN_KEYS:
        reasonLine = t("restricted.ownKeys.description");
        break;
      case PlaygroundRestrictionReason.SWITCHED_OFF:
        reasonLine = t("restricted.switchedOff.description");
        break;
      case PlaygroundRestrictionReason.OWN_BUDGETS:
        reasonLine = t("restricted.ownBudgets.description");
        break;
      default:
        reasonLine = t("restricted.enterprise.description");
    }
    const { text, action } = salesHandoffParts(reasonLine, handoff);
    return {
      known,
      restricted,
      reason,
      title: t("restricted.title"),
      description: markdown(text),
      action,
      tooltip: t("restricted.tooltip"),
    };
  }, [known, restricted, reason, handoff, t]);
}

export interface PlaygroundCapTooltips {
  connectors: string;
  mcpServers: string;
  customApis: string;
}

/** What a control disabled at a playground cap says, with the way to sales. */
export function usePlaygroundCapTooltips(): PlaygroundCapTooltips {
  const t = useTranslations("common.playground.caps");
  const handoff = useSalesHandoff("caps-notice");
  return useMemo(
    () => ({
      connectors: withSalesTail(t("connectorsTooltip"), handoff),
      mcpServers: withSalesTail(t("mcpServersTooltip"), handoff),
      customApis: withSalesTail(t("customApisTooltip"), handoff),
    }),
    [t, handoff]
  );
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
