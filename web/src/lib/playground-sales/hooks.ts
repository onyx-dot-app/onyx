"use client";

import { createContext, useContext, useMemo } from "react";
import { useTranslations } from "next-intl";
import { SvgHeadsetMic } from "@opal/icons";
import { useSettings } from "@/lib/settings/hooks";
import { useUser } from "@/providers/UserProvider";
import type { SalesHandoff, SalesSource } from "@/lib/playground-sales/types";

/** Opens the app-wide Talk to sales panel. Null outside its provider. */
export const SalesPanelContext = createContext<
  ((source: SalesSource) => void) | null
>(null);

/** The choices the Talk to sales panel offers on this deployment. */
export function useSalesChoices(): { email: boolean } {
  const { is_playground, playground_sales_email_enabled } = useSettings();
  return { email: Boolean(is_playground && playground_sales_email_enabled) };
}

/** How the current user reaches sales from `source`. Every surface that hands
 * off to sales appends `tail` to its sentence and, for an admin, renders
 * `action`. */
export function useSalesHandoff(source: SalesSource): SalesHandoff {
  const t = useTranslations("common.playground.sales");
  const { is_playground } = useSettings();
  const { isAdmin } = useUser();
  const choices = useSalesChoices();
  const open = useContext(SalesPanelContext);
  const canOpen = Boolean(is_playground && isAdmin && open && choices.email);

  return useMemo((): SalesHandoff => {
    if (!is_playground) return { kind: "none" };
    if (!isAdmin) return { kind: "askAdmin", tail: t("handoff.askAdmin") };
    if (!canOpen || !open) return { kind: "none" };
    return {
      kind: "panel",
      tail: t("handoff.talkToSales"),
      action: {
        icon: SvgHeadsetMic,
        label: t("button.label"),
        onClick: () => open(source),
      },
    };
  }, [is_playground, isAdmin, canOpen, open, source, t]);
}
