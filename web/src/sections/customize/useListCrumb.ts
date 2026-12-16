"use client";

import { useTranslations } from "next-intl";
import type { Route } from "next";
import { isAppRoute } from "@opal/navigation";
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
): `/admin/${CustomizeTab}` | ReturnType<typeof customizeTabHref> {
  return panel === "admin" ? `/admin/${tab}` : customizeTabHref(tab);
}

/** A tab's list in the panel that the page sits in: its name, its path, and
 * its URL as the user left it. */
function useLeftList(tab: CustomizeTab) {
  const t = useTranslations("customize.tabs");
  const path = customizeListPath(tab, usePanel());
  const query = customizeListQueries.get(path);
  return { label: t(tab), path, href: query ? `${path}?${query}` : path };
}

/** The first page in a subpage's trail: its list, as the user left it. */
export function useListCrumb(tab: CustomizeTab): SettingsTrailItem {
  const { label, href } = useLeftList(tab);
  return { label, href };
}

export interface ListBack {
  to: Route;
  label: string;
}

/** The props of a subpage's `BackLink` to its list, as the user left it. */
export function useListBack(tab: CustomizeTab): ListBack {
  const { label, path, href } = useLeftList(tab);
  return { to: isAppRoute(href) ? href : path, label };
}
