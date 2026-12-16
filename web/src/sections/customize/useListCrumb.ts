"use client";

import { useTranslations } from "next-intl";
import { usePanel } from "@/lib/customize/hooks";
import {
  customizeTabHref,
  type CustomizePanel,
  type CustomizeTab,
} from "@/lib/customize/paths";
import type { SettingsTrailItem } from "@opal/layouts";

/** The URL params that keep a list's filter, opened sections and search. */
export const CUSTOMIZE_LIST_PARAMS = ["filter", "expanded", "q"];

/** The query of each list view as the user last left it, by the list's path,
 * which the list sets and a subpage's list crumb returns to. Empty after a
 * page load. */
export const customizeListQueries = new Map<string, string>();

/** The path of a tab's list in a panel. */
export function customizeListPath(
  tab: CustomizeTab,
  panel: CustomizePanel
): string {
  return panel === "admin" ? `/admin/${tab}` : customizeTabHref(tab);
}

/** The first page in a subpage's trail: its list, in the panel it sits in,
 * as the user left it. */
export function useListCrumb(tab: CustomizeTab): SettingsTrailItem {
  const t = useTranslations("customize.tabs");
  const path = customizeListPath(tab, usePanel());
  const query = customizeListQueries.get(path);
  return {
    label: t(tab),
    href: query ? `${path}?${query}` : path,
  };
}
