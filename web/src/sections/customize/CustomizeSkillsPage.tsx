"use client";

import { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { SvgPlus } from "@opal/icons";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import { skillChatHref } from "@/lib/chat/mentions";
import { usePluginEntries, useSkillName } from "@/lib/customize/hooks";
import {
  groupBySection,
  searchItems,
  sectionId,
} from "@/lib/customize/catalog";
import {
  customizeTabHref,
  newSkillHref,
  pluginHref,
  pluginSkillHref,
  skillHref,
} from "@/lib/customize/paths";
import {
  listSkills,
  skillSection,
  skillSearchText,
  type SkillListItem,
} from "@/lib/customize/skills";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  useChatBuiltInSkillIds,
  useChatSkills,
  usePluginEnablement,
  useRefreshPluginLists,
  useSkillStatusBadge,
} from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import { needsAttention } from "@/lib/plugins/needs";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import SkillCreatePages from "@/sections/customize/SkillCreatePages";
import AddSkillMenu from "@/sections/customize/AddSkillMenu";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  InstallControl,
  useCatalogQuery,
  type CatalogCard,
} from "@/sections/customize/CustomizeList";
import { skillIcon } from "@/sections/customize/skillIcon";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import SkillReviewRequests from "@/sections/skills/SkillReviewRequests";
import { useCanCreatePlugins } from "@/lib/plugins/hooks";

export default function CustomizeSkillsPage() {
  const t = useTranslations("customize.skills");
  const catalogCopy = useTranslations("customize.catalog");
  const locale = useLocale();
  const navigation = useNavigation();
  const params = useParams<{ id?: string }>();
  const openId = params.id;
  const pathname = usePathname();
  const creating = pathname.endsWith("/new");
  const { isAdmin } = useUser();
  const revalidate = useRefreshPluginLists();
  const { isGlobalHolder: canManageOrgSkills } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const canCreate = useCanCreatePlugins();
  const { data, error, isLoading, refresh } = useUserSkills();
  const [query, setQuery] = useCatalogQuery("skills");
  const chatBuiltInIds = useChatBuiltInSkillIds();
  const skillName = useSkillName();
  const { entries: pluginEntries } = usePluginEntries("customize");
  // Try in chat links to the `/` menu's name for a skill it offers: a
  // built-in by its id, a skill by its plugin id, and a plugin's skill by
  // the plugin id and the skill's path. The menu's names can carry a source
  // prefix or a suffix, so the links read them and never build them.
  const chatSkills = useChatSkills({ builtIns: true });
  const chatHrefs = useMemo(() => {
    const hrefs = new Map<string, `/app?${string}`>();
    const add = (key: string, name: string) => {
      if (!hrefs.has(key)) hrefs.set(key, skillChatHref(name));
    };
    for (const skill of chatSkills.entries.skills) {
      const own = skill.name.slice(skill.name.lastIndexOf(":") + 1);
      if (skill.builtInSkillId) {
        add(`builtin:${skill.builtInSkillId}`, skill.name);
        add(`builtin:${skill.builtInSkillId}:${own}`, skill.name);
      }
      if (skill.pluginId) {
        add(`plugin:${skill.pluginId}`, skill.name);
        add(`plugin:${skill.pluginId}:${skill.path}`, skill.name);
      }
    }
    return hrefs;
  }, [chatSkills.entries.skills]);
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const enablement = usePluginEnablement(refresh, (skill) => {
    if (needsAttention(skill.plugin?.needs ?? [])) setTurnedOn(skill);
  });
  const statusBadge = useSkillStatusBadge();
  // Listed only when the skills change; the search filters them.
  const items = useMemo(
    () => (data ? listSkills(data, chatBuiltInIds, skillName, locale) : []),
    [data, chatBuiltInIds, skillName, locale]
  );
  const search = (list: readonly SkillListItem[]) =>
    searchItems(list, query, locale, skillSearchText);
  // The plugins to install that have a matching skill; the search points
  // to them on Plugins, under the filter that lists them: Discover, else
  // Created by you.
  const pluginMatches = query.trim()
    ? pluginEntries.filter(
        ({ skill: plugin, state }) =>
          state === "install" &&
          search(
            (plugin.plugin?.skills ?? []).map((entry) => ({
              type: "pluginSkill" as const,
              plugin,
              entry,
              state,
              name: entry.name,
            }))
          ).length > 0
      )
    : [];
  const ownMatches = pluginMatches.filter(
    ({ skill: plugin }) => sectionId(skillSection(plugin)) === "mine"
  ).length;
  const discoverMatches = pluginMatches.length - ownMatches;
  const pluginHint =
    discoverMatches > 0
      ? { count: discoverMatches, params: [["q", query.trim()]] }
      : {
          count: ownMatches,
          params: [
            ["filter", "mine"],
            ["q", query.trim()],
          ],
        };

  // A skill, a plugin's skill and the create pages are subpages in place of
  // the catalog. The skill page sends a plugin to Plugins.
  if (creating) return <SkillCreatePages onImported={revalidate} />;
  if (openId) return <CustomizeSkillPage key={openId} skillId={openId} />;

  function card(item: SkillListItem): CatalogCard {
    const { name, state } = item;
    if (item.type === "pluginSkill")
      return {
        id: `${item.plugin.id}/${item.entry.path}`,
        icon: skillIcon({ id: item.entry.path, ...item.entry }),
        title: name,
        description: item.entry.description,
        note: item.plugin.name,
        href: pluginSkillHref(pluginHref(item.plugin.id), item.entry.path),
        control: (
          <InstallControl
            state={state}
            status={statusBadge(item.plugin, state)}
            name={name}
            chatHref={chatHrefs.get(
              item.plugin.source === "builtin"
                ? `builtin:${item.plugin.name}:${item.entry.name}`
                : `plugin:${item.plugin.id}:${item.entry.path}`
            )}
          />
        ),
      };
    const { skill } = item;
    return {
      id: skill.id,
      icon: skillIcon(skill),
      title: name,
      description: skill.description,
      href: skillHref(skill.id),
      control: (
        <InstallControl
          state={state}
          status={statusBadge(skill, state)}
          name={name}
          disabled={enablement.isPending(skill.id)}
          onInstall={() => void enablement.setEnabled(skill, true)}
          onUninstall={() => void enablement.setEnabled(skill, false)}
          chatHref={chatHrefs.get(
            skill.source === "builtin"
              ? `builtin:${skill.name}`
              : `plugin:${skill.id}`
          )}
        />
      ),
    };
  }
  const sections = groupBySection(
    search(items),
    (item) =>
      // A built-in plugin's skill is from Onyx, not from a plugin the user
      // installed.
      item.type === "pluginSkill" && item.plugin.source === "custom"
        ? { category: "plugins" }
        : skillSection(item.type === "skill" ? item.skill : item.plugin),
    locale
  ).map((section) => ({
    ...section,
    items: section.items.map(card),
    link:
      section.id === "plugins"
        ? {
            label: catalogCopy("viewPlugins"),
            href: customizeTabHref("plugins"),
          }
        : undefined,
  }));

  return (
    <CustomizeCatalog
      tab="skills"
      query={query}
      onQueryChange={setQuery}
      sections={sections}
      canCreate={canCreate}
      empty={items.length === 0}
      emptyState={
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("empty.title")}
          description={t("empty.description")}
          action={
            canCreate && (
              <Button
                icon={SvgPlus}
                onClick={() => navigation.go(newSkillHref())}
              >
                {t("add.create")}
              </Button>
            )
          }
        />
      }
      searchHint={
        pluginHint.count > 0 && (
          <MessageCard
            variant="info"
            title={catalogCopy("pluginMatches", { count: pluginHint.count })}
            rightChildren={
              <Button
                size="sm"
                prominence="secondary"
                {...navigation.linkTo(
                  `${customizeTabHref("plugins")}?${new URLSearchParams(pluginHint.params)}`
                )}
              >
                {catalogCopy("viewPlugins")}
              </Button>
            }
          />
        )
      }
      adminLink={isAdmin}
      controls={canCreate && <AddSkillMenu />}
      loading={isLoading}
      error={error ? t("loadFailed") : false}
    >
      {canManageOrgSkills && !isAdmin && (
        <SkillReviewRequests onReviewed={revalidate} />
      )}
      {turnedOn && (
        <PluginTurnOnModal
          plugin={turnedOn}
          onClose={() => setTurnedOn(null)}
        />
      )}
    </CustomizeCatalog>
  );
}
