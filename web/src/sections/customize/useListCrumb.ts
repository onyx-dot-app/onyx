"use client";

import { useTranslations } from "next-intl";
import { useNavigation } from "@opal/navigation";
import { usePanel } from "@/lib/customize/hooks";
import { customizeTabHref, type CustomizeTab } from "@/lib/customize/paths";
import type { Crumb } from "@/sections/customize/CustomizePanel";
import { CUSTOMIZE_TAB_ICONS } from "@/sections/customize/CustomizeSidebarContent";

/** The first breadcrumb of a subpage: its list, in the panel it sits in. */
export function useListCrumb(tab: CustomizeTab): Crumb {
  const t = useTranslations("customize.tabs");
  const navigation = useNavigation();
  const panel = usePanel();
  const href =
    panel === "admin" ? (`/admin/${tab}` as const) : customizeTabHref(tab);
  return {
    label: t(tab),
    icon: CUSTOMIZE_TAB_ICONS[tab],
    href,
    onClick: () => navigation.go(href, { scroll: false }),
  };
}
