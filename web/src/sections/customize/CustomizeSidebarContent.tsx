"use client";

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
import { groupPlugins, PLUGIN_GROUPS } from "@/lib/customize/plugins";
import { groupSkills, SKILL_GROUPS } from "@/lib/customize/skills";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { memberPluginEntries, panelShowsSkill } from "@/lib/plugins/directory";
import { useChatBuiltInSkillIds } from "@/lib/skills/hooks";
import { useUser } from "@/providers/UserProvider";
import { skillIcon } from "@/sections/customize/skillIcon";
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
  const chatBuiltInIds = useChatBuiltInSkillIds();
  const { data, isLoading } = useUserSkills();
  const groups = data
    ? groupSkills(data, {
        userId: user?.id ?? null,
        chatBuiltInIds,
        query: "",
        status: "on",
        locale,
      })
    : null;
  return (
    <InstalledList
      tab="skills"
      loading={isLoading}
      // Built-in skills are only in the installed view, where they open
      // their preview.
      total={SKILL_GROUPS.reduce(
        (count, group) => count + (groups?.[group].length ?? 0),
        0
      )}
      items={SKILL_GROUPS.filter((group) => group !== "builtin").flatMap(
        (group) =>
          (groups?.[group] ?? []).map(
            (item): InstalledItem =>
              item.type === "skill"
                ? {
                    key: item.skill.id,
                    icon: skillIcon(item.skill),
                    name: item.skill.name,
                    href: skillHref(item.skill.id),
                    selected: pathname === skillHref(item.skill.id),
                  }
                : {
                    key: `${item.plugin.id}/${item.entry.path}`,
                    icon: skillIcon({ id: item.entry.path, ...item.entry }),
                    name: item.entry.name,
                    href: `${skillHref(item.plugin.id)}?skill=${encodeURIComponent(item.entry.path)}`,
                    selected:
                      pathname === skillHref(item.plugin.id) &&
                      openSkill === item.entry.path,
                  }
          )
      )}
    />
  );
}

function InstalledPlugins() {
  const locale = useLocale();
  const pathname = usePathname();
  const { user } = useUser();
  const { data, isLoading } = useUserSkills();
  const userEmail = user?.email ?? null;
  const entries = memberPluginEntries(
    (data?.customs ?? []).filter(
      (skill) => skill.kind === "plugin" && panelShowsSkill(skill, "customize")
    ),
    userEmail,
    locale
  );
  const groups = groupPlugins(entries, {
    userEmail,
    query: "",
    status: "on",
    locale,
  });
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
  const installed = groupIntegrations(data ?? [], "", locale).on;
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
