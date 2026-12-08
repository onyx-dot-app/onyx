"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { InputTypeIn, SidebarTab, Text } from "@opal/components";
import { SidebarLayouts } from "@opal/layouts";
import { SidebarLoader } from "@opal/loaders";
import { useFocusOnMount } from "@opal/hooks";
import { useNavigation, usePathname } from "@opal/navigation";
import { SvgBlocks, SvgLink, SvgPlug, SvgSearch } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import useUserSkills from "@/hooks/useUserSkills";
import { isInstalled, searchItems } from "@/lib/customize/catalog";
import {
  connectedIntegrations,
  integrationSearchText,
} from "@/lib/customize/integrations";
import {
  CUSTOMIZE_TABS,
  customizeTabHref,
  integrationHref,
  pluginHref,
  skillHref,
  type CustomizeTab,
  type PluginPagePath,
} from "@/lib/customize/paths";
import {
  useIntegrationDescription,
  usePluginEntries,
  useSkillName,
} from "@/lib/customize/hooks";
import { pluginSearchText } from "@/lib/customize/plugins";
import { installedSkills, skillSearchText } from "@/lib/customize/skills";
import {
  useIntegrationCatalog,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import { useChatBuiltInSkillIds } from "@/lib/skills/hooks";
import { awaitsReview } from "@/lib/skills/sharing";
import UnseenMarker from "@/refresh-components/UnseenMarker";
import { skillIcon } from "@/sections/customize/skillIcon";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

const CUSTOMIZE_TAB_ICONS = {
  skills: SvgBlocks,
  integrations: SvgLink,
  plugins: SvgPlug,
} satisfies Record<CustomizeTab, IconFunctionComponent>;

interface InstalledItem {
  key: string;
  icon: IconFunctionComponent;
  name: string;
  /** Muted text at the end of the row, such as a plugin's skill count. */
  note?: string;
  /** What the sidebar search matches: the same text as the item's catalog
   * search. */
  searchText: string;
  href:
    | `/app/customize/skills/${string}`
    | PluginPagePath
    | `/app/customize/integrations/${string}`;
  selected: boolean;
  /** Shows a dot: a publish request waits for an admin. */
  pendingReview?: boolean;
}

interface InstalledListProps {
  loading: boolean;
  items: InstalledItem[];
  /** The list holds connected integrations, not installed items. */
  connected?: boolean;
}

/** Everything the user has on the open tab. A search button in the header
 * opens a field in its place that filters the list as the user types;
 * Escape, or leaving it empty, closes the field. */
function InstalledList({
  loading,
  items,
  connected = false,
}: InstalledListProps) {
  const t = useTranslations("customize.installed");
  const pendingCopy = useTranslations("skills.modals.share.pendingReview");
  const navigation = useNavigation();
  const locale = useLocale();
  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const searchButton = useRef<HTMLElement>(null);
  const focusOnMount = useFocusOnMount<HTMLInputElement>();
  // Escape returns focus to the search button; a blur leaves it where the
  // user moved it.
  const refocusSearchButton = useRef(false);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- returns DOM focus to the search button when Escape closes the field
  useEffect(() => {
    if (searching || !refocusSearchButton.current) return;
    refocusSearchButton.current = false;
    searchButton.current?.focus();
  }, [searching]);
  if (!loading && items.length === 0) return null;
  const searchLabel = connected ? t("connectedSearch") : t("search");
  const shown = searchItems(items, query, locale, (item) => item.searchText);
  return (
    <SidebarLayouts.Section
      title={connected ? t("connectedTitle") : t("title")}
      action={
        loading
          ? undefined
          : {
              ref: searchButton,
              icon: SvgSearch,
              "aria-label": searchLabel,
              onClick: () => setSearching(true),
            }
      }
      header={
        searching ? (
          <InputTypeIn
            ref={focusOnMount}
            variant="internal"
            size="md"
            icon="search"
            placeholder={searchLabel}
            aria-label={searchLabel}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== "Escape") return;
              // Handled here, so outer Escape handlers such as the folded
              // sidebar's peek card leave it alone.
              event.preventDefault();
              setQuery("");
              refocusSearchButton.current = true;
              setSearching(false);
            }}
            onBlur={(event) => {
              if (event.target.value === "") setSearching(false);
            }}
            clearButton
          />
        ) : undefined
      }
    >
      {loading ? (
        <SidebarLoader count={4} />
      ) : (
        <>
          {shown.map((item) => (
            <SidebarTab
              key={item.key}
              icon={item.icon}
              {...navigation.linkTo(item.href)}
              selected={item.selected}
              rightChildrenAtRest={item.note ? "4.5rem" : item.pendingReview}
              rightChildren={
                item.pendingReview ? (
                  <UnseenMarker
                    label={pendingCopy("title")}
                    className="mx-2 block"
                  />
                ) : item.note ? (
                  <Text
                    font="secondary-body"
                    color="text-03"
                    wordWrap="whitespace-nowrap"
                  >
                    {item.note}
                  </Text>
                ) : undefined
              }
            >
              {item.name}
            </SidebarTab>
          ))}
        </>
      )}
    </SidebarLayouts.Section>
  );
}

function InstalledSkills() {
  const t = useTranslations("customize.installed");
  const locale = useLocale();
  const pathname = usePathname();
  const skillName = useSkillName();
  const chatBuiltInIds = useChatBuiltInSkillIds();
  const { data, isLoading } = useUserSkills();
  // Let the open list load before fetching setup cards for Integrations.
  useIntegrationCatalog(!!data && pathname === customizeTabHref("skills"));
  const { entries } = usePluginEntries("customize");
  const items = useMemo(
    () =>
      data ? installedSkills(data, chatBuiltInIds, skillName, locale) : [],
    [data, chatBuiltInIds, skillName, locale]
  );
  const plugins = entries.filter((entry) => isInstalled(entry.state));
  // The standalone skills, then one row per installed plugin that opens
  // its skills.
  return (
    <InstalledList
      loading={isLoading}
      items={[
        ...items.map(
          (item): InstalledItem => ({
            key: item.skill.id,
            icon: skillIcon(item.skill),
            name: item.name,
            searchText: skillSearchText(item),
            href: skillHref(item.skill.id),
            selected: pathname === skillHref(item.skill.id),
            pendingReview: awaitsReview(item.skill),
          })
        ),
        ...plugins.flatMap((entry): InstalledItem[] => {
          const skills = entry.skill.plugin?.skills ?? [];
          return skills.length === 0
            ? []
            : [
                {
                  key: entry.skill.id,
                  icon: skillIcon(entry.skill),
                  name: entry.skill.name,
                  note: t("skillCount", { count: skills.length }),
                  searchText: pluginSearchText(entry),
                  href: pluginHref(entry.skill.id, "skills"),
                  selected: false,
                },
              ];
        }),
      ]}
    />
  );
}

function InstalledPlugins() {
  const pathname = usePathname();
  const {
    skills: { data, isLoading },
    entries,
  } = usePluginEntries("customize");
  useIntegrationCatalog(!!data && pathname === customizeTabHref("plugins"));
  return (
    <InstalledList
      loading={isLoading}
      items={entries.flatMap((entry) =>
        isInstalled(entry.state)
          ? [
              {
                key: entry.skill.id,
                icon: skillIcon(entry.skill),
                name: entry.skill.name,
                searchText: pluginSearchText(entry),
                href: pluginHref(entry.skill.id),
                selected: pathname.startsWith(pluginHref(entry.skill.id)),
              },
            ]
          : []
      )}
    />
  );
}

function ConnectedIntegrations() {
  const locale = useLocale();
  const describe = useIntegrationDescription();
  const pathname = usePathname();
  const { data, isLoading } = useMemberIntegrations(true, {
    includeExamples: true,
  });
  const connected = useMemo(
    () => connectedIntegrations(data ?? [], locale),
    [data, locale]
  );
  return (
    <InstalledList
      connected
      loading={isLoading}
      items={connected.map((integration) => ({
        key: String(integration.id),
        icon: integrationLogo(integration),
        name: integration.name,
        searchText: integrationSearchText(integration, describe(integration)),
        href: integrationHref(integration.id),
        selected: pathname === integrationHref(integration.id),
      }))}
    />
  );
}

/** The Customize window: one tab per Customize list, then what the user
 * installed from the open tab. */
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
      {open === "integrations" && <ConnectedIntegrations />}
    </SidebarLayouts.Body>
  );
}
