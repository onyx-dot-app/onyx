"use client";

import { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button, MessageCard, Text } from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { Section } from "@opal/layouts";
import { SvgPackage, SvgUploadCloud } from "@opal/icons";
import { PageLoader } from "@opal/loaders";
import { SvgGitHub } from "@opal/logos";
import { useNavigation, useParams, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { searchItems } from "@/lib/customize/catalog";
import {
  PLUGIN_GROUPS,
  groupPlugins,
  pluginSearchText,
} from "@/lib/customize/plugins";
import { usePanel, usePluginEntries } from "@/lib/customize/hooks";
import {
  isPluginId,
  createPluginHref,
  marketplacesHref,
  pluginHref,
  pluginsHref,
} from "@/lib/customize/paths";
import MemberPluginDetailPage from "@/sections/plugins/MemberPluginDetailPage";
import { pluginSwitch, type MemberPluginEntry } from "@/lib/plugins/directory";
import {
  useNameInUseCopy,
  usePluginEnablement,
  useRefreshPluginLists,
} from "@/lib/skills/hooks";
import { useMarketplaceAdded, useMarketplaces } from "@/lib/marketplaces/hooks";
import { needsAttention } from "@/lib/plugins/needs";
import { canManageSkill } from "@/lib/skills/sharing";
import type { CustomSkill, Skill } from "@/lib/skills/types";
import { useUser } from "@/providers/UserProvider";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import AddSkillMenu from "@/sections/customize/AddSkillMenu";
import {
  AdminListLayout,
  CustomizeCatalog,
  CustomizeEmpty,
  type CatalogCard,
  type CatalogGroup,
} from "@/sections/customize/CustomizeList";
import { skillIcon } from "@/sections/customize/skillIcon";
import MarketplacesPages, {
  marketplacesViewParam,
  parseMarketplacesView,
  type MarketplacesView,
} from "@/sections/marketplaces/MarketplacesPages";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import UploadPluginFlow from "@/sections/plugins/UploadPluginFlow";
import AdminSkillsTable from "@/sections/skills/AdminSkillsTable";
import GroupFilter, { useGroupFilter } from "@/sections/skills/GroupFilter";
import { usePluginBulkActions } from "@/sections/skills/usePluginBulkActions";

/** The Plugins tab is the catalog of plugins to install; the admin panel
 * lists every plugin the admin sees in one table. In both panels a plugin,
 * the marketplaces and the upload are subpages. */
export default function CustomizePluginsPage() {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const panel = usePanel();
  const params = useParams<{ pluginId?: string }>();
  const openId =
    params.pluginId && isPluginId(params.pluginId) ? params.pluginId : null;
  const adminCopy = useTranslations("admin.plugins");
  const adminTableCopy = useTranslations("skills.adminTable");
  const marketplaceCopy = useTranslations("plugins.marketplaces");
  const onMarketplaceAdded = useMarketplaceAdded();
  const marketplaceList = useMarketplaces();
  const locale = useLocale();
  const { isAdmin } = useUser();
  const revalidate = useRefreshPluginLists();
  const nameInUseCopy = useNameInUseCopy();
  const { skills, entries, userEmail } = usePluginEntries(panel);
  const [query, setQuery] = useState("");
  const [source, setSource] = useState<string | null>(null);
  const [sharing, setSharing] = useState<CustomSkill | null>(null);
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const searchParams = useSearchParams();
  const marketplacesView = parseMarketplacesView(
    searchParams.get("marketplaces")
  );
  const creating = searchParams.get("create") !== null;
  const pluginsCrumb = useListCrumb("plugins");
  const openPlugin = (id: string) =>
    navigation.go(pluginHref(id, undefined, panel));
  function openMarketplaces(view: MarketplacesView) {
    navigation.go(marketplacesHref(panel, marketplacesViewParam(view)));
  }
  const uploadPlugin = () => navigation.go(createPluginHref(panel));
  const addMarketplace = () => openMarketplaces({ kind: "add" });

  const enablement = usePluginEnablement(skills.refresh, (skill) => {
    if (needsAttention(skill.plugin?.needs ?? [])) setTurnedOn(skill);
  });
  // The admin panel lists every plugin; elsewhere installed plugins are
  // groups and the rest are the catalog. Grouped only when the entries
  // change; the search filters the groups.
  const [groups, notInstalled] = useMemo(() => {
    const options = { userEmail, locale };
    return [
      groupPlugins(entries, {
        ...options,
        status: panel === "admin" ? "all" : "on",
      }),
      panel === "admin"
        ? null
        : groupPlugins(entries, { ...options, status: "off" }),
    ];
  }, [entries, userEmail, locale, panel]);
  const search = (list: readonly MemberPluginEntry[]) =>
    searchItems(list, query, locale, pluginSearchText);

  // A plugin from a marketplace comes from that marketplace; every other one
  // is the organization's.
  const organization = adminTableCopy("organizationLibrary");
  const sourceOf = (entry: MemberPluginEntry) =>
    entry.marketplace?.name ?? organization;

  // The table keeps the entries' order: by name.
  const shownIds = new Set(
    PLUGIN_GROUPS.flatMap((group) =>
      search(groups[group]).map((entry) => entry.id)
    )
  );
  const allAdminRows = entries.filter((entry) => shownIds.has(entry.id));
  const adminSources = [...new Set(allAdminRows.map(sourceOf))].sort(
    (a, b) => Number(b === organization) - Number(a === organization)
  );
  const groupFilter = useGroupFilter(allAdminRows.map((entry) => entry.skill));
  const adminRows = allAdminRows
    .filter((entry) => source === null || sourceOf(entry) === source)
    .map((entry) => entry.skill)
    .filter(groupFilter.matches);
  const bulk = usePluginBulkActions({
    items: adminRows,
    enablement,
    noun: "plugin",
  });

  const addMenu = (
    <AddSkillMenu
      upload="plugin"
      onUploadPlugin={uploadPlugin}
      onAddMarketplace={addMarketplace}
    />
  );
  const showMarketplaces =
    marketplaceList.isLoading ||
    (marketplaceList.marketplaces?.length ?? 0) > 0 ||
    marketplaceList.error !== undefined;
  const manageMarketplaces = showMarketplaces && (
    <Button
      prominence="tertiary"
      icon={SvgPackage}
      aria-label={t("plugins.manageMarketplaces")}
      tooltip={t("plugins.manageMarketplaces")}
      onClick={() => openMarketplaces({ kind: "list" })}
    >
      {marketplaceCopy("page.title")}
    </Button>
  );

  const modals = (
    <>
      {turnedOn && (
        <PluginTurnOnModal
          plugin={turnedOn}
          onClose={() => setTurnedOn(null)}
        />
      )}
      {panel === "admin" && bulk.modals}
      {sharing && (
        <ShareSkillModal
          mode="edit"
          skillId={sharing.id}
          fallbackTitle={sharing.name}
          open
          onClose={() => setSharing(null)}
          onSaved={revalidate}
        />
      )}
    </>
  );

  if (openId) return <MemberPluginDetailPage key={openId} pluginId={openId} />;
  if (creating)
    return (
      <UploadPluginFlow
        onClose={() => navigation.go(pluginsHref(panel))}
        page={{ trail: [pluginsCrumb], icon: SvgUploadCloud }}
      />
    );
  if (marketplacesView)
    return (
      <MarketplacesPages
        view={marketplacesView}
        list={marketplaceList}
        onView={openMarketplaces}
        onOpenPlugin={openPlugin}
        onAdded={(marketplace) => {
          onMarketplaceAdded(marketplace);
          openMarketplaces({ kind: "detail", id: marketplace.id });
        }}
      />
    );

  const emptyState = (
    <CustomizeEmpty
      illustration={SvgNoResult}
      title={
        entries.length > 0
          ? t("plugins.noMatches.title")
          : t("plugins.empty.title")
      }
      description={
        entries.length > 0
          ? t("skills.noMatches.description")
          : t("plugins.empty.description")
      }
      action={
        entries.length > 0 ? (
          <Button prominence="secondary" onClick={() => setQuery("")}>
            {t("plugins.noMatches.clear")}
          </Button>
        ) : (
          <Section
            flexDirection="row"
            justifyContent="center"
            gap={2}
            height="auto"
            wrap
          >
            <Button icon={SvgUploadCloud} onClick={uploadPlugin}>
              {t("plugins.empty.upload")}
            </Button>
            {/* Only once the list loads empty: no flash for users who already
                have marketplaces. */}
            {marketplaceList.marketplaces?.length === 0 && (
              <Button
                prominence="secondary"
                icon={SvgGitHub}
                onClick={addMarketplace}
              >
                {marketplaceCopy("add.menuItem")}
              </Button>
            )}
          </Section>
        )
      }
    />
  );

  if (panel === "admin") {
    const setSearch = (next: string) => {
      setQuery(next);
      bulk.reset();
    };
    return (
      <AdminListLayout
        tab="plugins"
        icon={ADMIN_ROUTES.PLUGINS.icon}
        description={adminCopy("description")}
        sources={adminSources.map((title) => ({ value: title, title }))}
        source={source}
        onSource={(next) => {
          setSource(next);
          bulk.reset();
        }}
        trailing={manageMarketplaces}
        controls={addMenu}
      >
        {bulk.failures}
        {skills.isLoading ? (
          <PageLoader />
        ) : skills.error ? (
          <MessageCard
            variant="error"
            outerPadding={1}
            innerPadding={1}
            title={t("plugins.loadFailed")}
          />
        ) : (
          <AdminSkillsTable
            search={{
              value: query,
              onChange: setSearch,
              placeholder: t("search"),
              readOnly: bulk.busy,
            }}
            filters={
              groupFilter.groups.length > 0 && (
                <GroupFilter
                  filter={groupFilter}
                  disabled={bulk.busy}
                  onChange={bulk.reset}
                />
              )
            }
            actions={bulk.toolbarActions}
            emptyState={emptyState}
            label={adminCopy("title")}
            skills={adminRows}
            bulk={bulk}
            onOpen={(skill) => openPlugin(skill.id)}
            onShare={setSharing}
            onDelete={(skill) => bulk.confirmDelete([skill])}
            canSelect={canManageSkill}
          />
        )}
        {modals}
      </AdminListLayout>
    );
  }

  function card(entry: MemberPluginEntry, subtitle?: string): CatalogCard {
    return {
      id: entry.id,
      icon: skillIcon(entry.skill),
      title: entry.name,
      // A plugin with a skill that does not load says which plugin keeps
      // the name.
      description: entry.skill.name_in_use
        ? nameInUseCopy(entry.skill.name_in_use)
        : subtitle
          ? t("skills.subtitle", {
              source: subtitle,
              description: entry.description ?? "",
            })
          : (entry.description ?? undefined),
      label: t("skills.open", { name: entry.name }),
      onOpen: () => openPlugin(entry.id),
    };
  }
  const installed: CatalogGroup[] = PLUGIN_GROUPS.map((group) => ({
    title: t(`skills.groups.${group}`),
    // Two marketplaces can hold a plugin of one name.
    items: search(groups[group]).map((entry) =>
      card(
        entry,
        entry.marketplace
          ? t("skills.source.marketplace", {
              name: entry.marketplace.name,
              scope: entry.marketplace.personal ? "personal" : "company",
            })
          : undefined
      )
    ),
  }));
  // Each marketplace is a source; organization-wide and shared plugins are
  // both "Shared with you", the first source after All.
  const sharedTitle = t("skills.groups.shared");
  const toAdd = PLUGIN_GROUPS.flatMap((group) =>
    search(notInstalled?.[group] ?? []).map((entry) => ({
      entry,
      title:
        group === "marketplace" && entry.marketplace
          ? entry.marketplace.name
          : t(`skills.groups.${group === "organization" ? "shared" : group}`),
    }))
  );
  const available: CatalogGroup[] = [
    ...new Set(toAdd.map(({ title }) => title)),
  ]
    .sort((a, b) => Number(b === sharedTitle) - Number(a === sharedTitle))
    .map((title) => ({
      title,
      items: toAdd
        .filter((item) => item.title === title)
        .map(({ entry }) => ({
          ...card(entry),
          add: {
            label: t("catalog.install", { name: entry.name }),
            disabled:
              pluginSwitch(entry).blocked !== null ||
              enablement.isPending(entry.id),
            onClick: () => void enablement.setEnabled(entry.skill, true),
          },
        })),
    }));
  // The installed plugins are in the sidebar and one click away; the page is
  // the catalog of the ones to install, by source.
  return (
    <CustomizeCatalog
      tab="plugins"
      query={query}
      onQueryChange={setQuery}
      available={available}
      installed={installed}
      installedTotal={PLUGIN_GROUPS.reduce(
        (total, group) => total + groups[group].length,
        0
      )}
      trailing={manageMarketplaces}
      loading={skills.isLoading}
      error={skills.error ? t("plugins.loadFailed") : false}
      adminLink={isAdmin}
      controls={addMenu}
      empty={
        entries.length === 0 ? (
          emptyState
        ) : (
          <Text as="p" font="main-ui-body" color="text-03">
            {t("plugins.available.none")}
          </Text>
        )
      }
    >
      {modals}
    </CustomizeCatalog>
  );
}
