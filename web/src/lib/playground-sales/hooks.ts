"use client";

import { createContext, useCallback, useContext, useMemo } from "react";
import { useTranslations } from "next-intl";
import { SvgHeadsetMic } from "@opal/icons";
import { toast } from "@opal/layouts";
import { useSettings } from "@/lib/settings/hooks";
import { useUser } from "@/providers/UserProvider";
import type { SalesHandoff, SalesSource } from "@/lib/playground-sales/types";
import {
  playgroundRefusalDetail,
  salesHandoffParts,
} from "@/lib/playground-sales/utils";

/** Opens the app-wide Talk to sales panel. Null outside its provider. */
export const SalesPanelContext = createContext<
  ((source: SalesSource) => void) | null
>(null);

export interface SalesChoices {
  /** The cal.com booking link, when calls are offered. */
  calLink: string | null;
  /** Whether a question can be emailed to sales. */
  email: boolean;
}

/** The choices the Talk to sales panel offers on this deployment. */
export function useSalesChoices(): SalesChoices {
  const {
    is_playground,
    playground_sales_cal_link,
    playground_sales_email_enabled,
  } = useSettings();
  return {
    calLink: (is_playground && playground_sales_cal_link) || null,
    email: Boolean(is_playground && playground_sales_email_enabled),
  };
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
  const canOpen = Boolean(
    is_playground && isAdmin && open && (choices.calLink || choices.email)
  );

  return useMemo((): SalesHandoff => {
    if (!is_playground) return { kind: "none" };
    const withTail = (tail: string) => (sentence: string) =>
      t("handoff.withTail", { sentence, tail });
    if (!isAdmin) {
      return { kind: "askAdmin", withTail: withTail(t("handoff.askAdmin")) };
    }
    if (!canOpen || !open) return { kind: "none" };
    return {
      kind: "panel",
      withTail: withTail(t("handoff.talkToSales")),
      action: {
        icon: SvgHeadsetMic,
        label: t("button.label"),
        onClick: () => open(source),
      },
    };
  }, [is_playground, isAdmin, canOpen, open, source, t]);
}

/** Shows a playground refusal as an error toast with the way to sales.
 * Returns false for any other error, so the caller shows its own message.
 *
 *   if (!showRefusal(error)) toast.error(error.message);
 */
export function usePlaygroundRefusalToast(): (error: unknown) => boolean {
  const handoff = useSalesHandoff("refusal-toast");
  return useCallback(
    (error: unknown) => {
      const detail = playgroundRefusalDetail(error);
      if (detail === null) return false;
      const { text, action } = salesHandoffParts(detail, handoff);
      toast.error(text, action ? { action } : undefined);
      return true;
    },
    [handoff]
  );
}
