"use client";

import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts } from "@opal/layouts";
import { useNavigation, usePathname } from "@opal/navigation";
import { SvgBlocks, SvgLink, SvgOnyxOctagon, SvgPlug } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import useUserSkills from "@/hooks/useUserSkills";
import { useAgentsOnlyCustomize } from "@/lib/customize/hooks";
import { useIntegrationCatalog } from "@/lib/integrations/hooks";
import {
  CUSTOMIZE_TABS,
  customizeTabHref,
  type CustomizeTab,
} from "@/lib/customize/paths";

const CUSTOMIZE_TAB_ICONS = {
  skills: SvgBlocks,
  integrations: SvgLink,
  plugins: SvgPlug,
  agents: SvgOnyxOctagon,
} satisfies Record<CustomizeTab, IconFunctionComponent>;

/** The Customize window: navigation only, one tab per Customize list. */
export default function CustomizeSidebarContent() {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const pathname = usePathname();
  const tabs: readonly CustomizeTab[] = useAgentsOnlyCustomize()
    ? ["agents"]
    : CUSTOMIZE_TABS;
  const isOpen = (tab: CustomizeTab) => {
    const href = customizeTabHref(tab);
    return pathname === href || pathname.startsWith(`${href}/`);
  };
  // A plugin's needs and the Integrations tab read the catalog, so it loads
  // once the Skills or Plugins list has its data.
  const onList =
    pathname === customizeTabHref("skills") ||
    pathname === customizeTabHref("plugins");
  const skills = useUserSkills(onList);
  useIntegrationCatalog(onList && !!skills.data);
  return (
    <SidebarLayouts.Body scrollKey="customize-sidebar">
      <SidebarLayouts.Section>
        {tabs.map((tab) => (
          <SidebarTab
            key={tab}
            icon={CUSTOMIZE_TAB_ICONS[tab]}
            {...navigation.linkTo(customizeTabHref(tab))}
            selected={isOpen(tab)}
          >
            {t(`tabs.${tab}`)}
          </SidebarTab>
        ))}
      </SidebarLayouts.Section>
    </SidebarLayouts.Body>
  );
}
