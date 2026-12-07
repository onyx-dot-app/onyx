"use client";

import { useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts } from "@opal/layouts";
import { SidebarLoader } from "@opal/loaders";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { SvgBlocks, SvgLink, SvgMoreHorizontal, SvgPlug } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import useUserSkills from "@/hooks/useUserSkills";
import { groupIntegrations } from "@/lib/customize/integrations";
import {
  CUSTOMIZE_TABS,
  customizeTabHref,
  installedHref,
  integrationHref,
  pluginHref,
  skillHref,
  type CustomizeTab,
  type PluginPagePath,
} from "@/lib/customize/paths";
import { usePluginEntries } from "@/lib/customize/hooks";
import { groupPlugins, PLUGIN_GROUPS } from "@/lib/customize/plugins";
import { groupSkills, SKILL_GROUPS } from "@/lib/customize/skills";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { useChatBuiltInSkillIds } from "@/lib/skills/hooks";
import { awaitsReview } from "@/lib/skills/sharing";
import { useUser } from "@/providers/UserProvider";
import UnseenMarker from "@/refresh-components/UnseenMarker";
import { skillIcon, skillItemLink } from "@/sections/customize/skillIcon";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

export const CUSTOMIZE_TAB_ICONS = {
  skills: SvgBlocks,
  integrations: SvgLink,
  plugins: SvgPlug,
} satisfies Record<CustomizeTab, IconFunctionComponent>;

interface InstalledItem {
  key: string;
  icon: IconFunctionComponent;
  name: string;
  href:
    | `/app/customize/skills/${string}`
    | PluginPagePath
    | `/app/customize/integrations/${string}`;
  selected: boolean;
  /** Shows a dot: a publish request waits for an admin. */
  pendingReview?: boolean;
}

/** The sidebar shows this many installed items; View all opens the rest. */
const SIDEBAR_LIMIT = 10;

interface InstalledListProps {
  tab: CustomizeTab;
  loading: boolean;
  items: InstalledItem[];
  /** All the installed view holds, when it has more than `items`, such as
   * built-in skills. @default items.length */
  total?: number;
}

/** The first installed items of the open tab, then View all when there are
 * more. */
function InstalledList({
  tab,
  loading,
  items,
  total = items.length,
}: InstalledListProps) {
  const t = useTranslations("customize.installed");
  const pendingCopy = useTranslations("skills.modals.share.pendingReview");
  const navigation = useNavigation();
  const pathname = usePathname();
  if (!loading && total === 0) return null;
  return (
    <SidebarLayouts.Section title={t("title")}>
      {loading ? (
        <SidebarLoader count={4} />
      ) : (
        <>
          {items.slice(0, SIDEBAR_LIMIT).map((item) => (
            <SidebarTab
              key={item.key}
              icon={item.icon}
              {...navigation.linkTo(item.href)}
              selected={item.selected}
              rightChildrenAtRest={item.pendingReview}
              rightChildren={
                item.pendingReview ? (
                  <UnseenMarker
                    label={pendingCopy("title")}
                    className="mx-2 block"
                  />
                ) : undefined
              }
            >
              {item.name}
            </SidebarTab>
          ))}
          {total > Math.min(items.length, SIDEBAR_LIMIT) && (
            <SidebarTab
              icon={SvgMoreHorizontal}
              {...navigation.linkTo(installedHref(tab))}
              selected={pathname === installedHref(tab)}
            >
              {t("viewAll", { count: total })}
            </SidebarTab>
          )}
        </>
      )}
    </SidebarLayouts.Section>
  );
}

function InstalledSkills() {
  const locale = useLocale();
  const pathname = usePathname();
  const openSkill = useSearchParams().get("skill");
  const { user } = useUser();
  const userId = user?.id ?? null;
  const chatBuiltInIds = useChatBuiltInSkillIds();
  const { data, isLoading } = useUserSkills();
  const items = useMemo(() => {
    if (!data) return [];
    const groups = groupSkills(data, {
      userId,
      chatBuiltInIds,
      status: "on",
      locale,
    });
    return SKILL_GROUPS.flatMap((group) => groups[group]);
  }, [data, userId, chatBuiltInIds, locale]);
  return (
    <InstalledList
      tab="skills"
      loading={isLoading}
      // Built-in skills are only in the installed view, where they open
      // their preview.
      total={items.length}
      items={items
        .filter(
          (item) => item.type !== "skill" || item.skill.source !== "builtin"
        )
        .map(
          (item): InstalledItem => ({
            ...skillItemLink(item),
            selected:
              item.type === "skill"
                ? pathname === skillHref(item.skill.id)
                : pathname === skillHref(item.plugin.id) &&
                  openSkill === item.entry.path,
            pendingReview: item.type === "skill" && awaitsReview(item.skill),
          })
        )}
    />
  );
}

function InstalledPlugins() {
  const locale = useLocale();
  const pathname = usePathname();
  const {
    skills: { isLoading },
    entries,
    userEmail,
  } = usePluginEntries("customize");
  const groups = useMemo(
    () => groupPlugins(entries, { userEmail, status: "on", locale }),
    [entries, userEmail, locale]
  );
  return (
    <InstalledList
      tab="plugins"
      loading={isLoading}
      items={PLUGIN_GROUPS.flatMap((group) =>
        groups[group].map((entry) => ({
          key: entry.id,
          icon: skillIcon(entry.skill),
          name: entry.name,
          href: pluginHref(entry.id),
          selected: pathname.startsWith(pluginHref(entry.id)),
        }))
      )}
    />
  );
}

function InstalledIntegrations() {
  const locale = useLocale();
  const pathname = usePathname();
  const { data, isLoading } = useMemberIntegrations();
  const installed = useMemo(
    () => groupIntegrations(data ?? [], locale).on,
    [data, locale]
  );
  return (
    <InstalledList
      tab="integrations"
      loading={isLoading}
      items={installed.map((integration) => ({
        key: String(integration.id),
        icon: integrationLogo(integration),
        name: integration.name,
        href: integrationHref(integration.id),
        selected: pathname === integrationHref(integration.id),
      }))}
    />
  );
}

/** The Customize window: one tab per Customize list, then what the user
 * installed from the open tab. The lists read the same cached data
 * as the pages, so the sidebar adds no requests. */
export default function CustomizeSidebarContent() {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const pathname = usePathname();
  const isOpen = (tab: CustomizeTab) => {
    const href = customizeTabHref(tab);
    return pathname === href || pathname.startsWith(`${href}/`);
  };
  const open = CUSTOMIZE_TABS.find(isOpen);
  return (
    <SidebarLayouts.Body scrollKey="customize-sidebar">
      <SidebarLayouts.Section>
        {CUSTOMIZE_TABS.map((tab) => (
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
      {open === "skills" && <InstalledSkills />}
      {open === "plugins" && <InstalledPlugins />}
      {open === "integrations" && <InstalledIntegrations />}
    </SidebarLayouts.Body>
  );
}
