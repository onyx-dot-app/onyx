"use client";

import { useTranslations } from "next-intl";
import { usePanel } from "@/lib/customize/hooks";
import { customizeTabHref, type CustomizeTab } from "@/lib/customize/paths";
import type { SettingsTrailItem } from "@opal/layouts";

/** The first page in a subpage's trail: its list, in the panel it sits in. */
export function useListCrumb(tab: CustomizeTab): SettingsTrailItem {
  const t = useTranslations("customize.tabs");
  const panel = usePanel();
  return {
    label: t(tab),
    href: panel === "admin" ? `/admin/${tab}` : customizeTabHref(tab),
  };
}
