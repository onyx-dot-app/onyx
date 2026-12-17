"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { Section } from "@opal/layouts";
import {
  SvgCheckSquare,
  SvgPackage,
  SvgSliders,
  SvgUploadCloud,
} from "@opal/icons";
import { PageLoader } from "@opal/loaders";
import { SvgGitHub } from "@opal/logos";
import { useNavigation, useParams, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { groupBySection, searchItems } from "@/lib/customize/catalog";
import { pluginSearchText } from "@/lib/customize/plugins";
import { originCounts } from "@/lib/customize/sources";
import { skillSection } from "@/lib/customize/skills";
import { usePanel, usePluginEntries } from "@/lib/customize/hooks";
import {
  isPluginId,
  createPluginHref,
  marketplacesHref,
  pluginAdminPageHref,
  pluginHref,
  pluginsHref,
  uploadPluginVersionHref,
  CUSTOMIZE_SUBVIEW_PARAMS,
} from "@/lib/customize/paths";
import MemberPluginDetailPage from "@/sections/plugins/MemberPluginDetailPage";
import type { MemberPluginEntry } from "@/lib/plugins/directory";
import {
  usePluginEnablement,
  usePluginUserCounts,
  useRefreshPluginLists,
  useReviewRequests,
  useSkillStatusBadge,
} from "@/lib/skills/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { useMarketplaceAdded, useMarketplaces } from "@/lib/marketplaces/hooks";
import { needsAttention } from "@/lib/plugins/needs";
import { isPartlySupported } from "@/lib/plugins/support";
import type { CustomSkill, Skill } from "@/lib/skills/types";
import { useUser } from "@/providers/UserProvider";
import { useListBack } from "@/sections/customize/useListCrumb";
import { BackLink } from "@/sections/customize/CustomizeDetailLayout";
import AddSkillMenu from "@/sections/customize/AddSkillMenu";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  InstallControl,
  useCatalogQuery,
  type CatalogCard,
} from "@/sections/customize/CustomizeList";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import { skillIcon } from "@/sections/customize/skillIcon";
import MarketplacesPages, {
  marketplacesViewParam,
  parseMarketplacesView,
  type MarketplacesView,
} from "@/sections/marketplaces/MarketplacesPages";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import {
  PluginPolicyPage,
  PluginRequestsPage,
} from "@/sections/plugins/PluginAdminPages";
import UploadPluginFlow from "@/sections/plugins/UploadPluginFlow";
import AdminSkillsTable, {
  NO_ADMIN_SKILLS_FILTERS,
  type AdminSkillsFilters,
} from "@/sections/skills/AdminSkillsTable";
import { useCanCreatePlugins } from "@/lib/plugins/hooks";

/** The Plugins tab is the catalog of plugins to install. The admin panel
 * lists every plugin the admin sees in one table. A plugin, the marketplaces,
 * the upload and the admin panel's requests and policy are subpages. */
export default function CustomizePluginsPage() {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const panel = usePanel();
  const params = useParams<{ pluginId?: string }>();
  const openId =
    params.pluginId && isPluginId(params.pluginId) ? params.pluginId : null;
  const adminCopy = useTranslations("admin.plugins");
  const marketplaceCopy = useTranslations("plugins.marketplaces");
  const requestsCopy = useTranslations("plugins.requests");
  const policyCopy = useTranslations("plugins.policy");
  const onMarketplaceAdded = useMarketplaceAdded();
  const marketplaceList = useMarketplaces();
  const locale = useLocale();
  const { isAdmin } = useUser();
  const canCreate = useCanCreatePlugins();
  const revalidate = useRefreshPluginLists();
  const { skills, entries } = usePluginEntries(panel);
  const [sharing, setSharing] = useState<CustomSkill | null>(null);
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const [adminFilters, setAdminFilters] = useState<AdminSkillsFilters>(
    NO_ADMIN_SKILLS_FILTERS
  );
  const searchParams = useSearchParams();
  const marketplacesView = parseMarketplacesView(
    searchParams.get(CUSTOMIZE_SUBVIEW_PARAMS.marketplaces)
  );
  const creating = searchParams.get(CUSTOMIZE_SUBVIEW_PARAMS.create) !== null;
  // The publish requests and Default Access take an organization-wide plugin
  // manager, and only the admin panel has these pages.
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const hasAdminPages = panel === "admin" && isOrganizationManager;
  const requestCount = useReviewRequests(hasAdminPages).data?.length ?? 0;
  const userCounts = usePluginUserCounts(hasAdminPages);
  const showsRequests =
    hasAdminPages &&
    searchParams.get(CUSTOMIZE_SUBVIEW_PARAMS.requests) !== null;
  const showsPolicy =
    hasAdminPages && searchParams.get(CUSTOMIZE_SUBVIEW_PARAMS.policy) !== null;
  const [query, setQuery] = useCatalogQuery("plugins");
  const pluginsBack = useListBack("plugins");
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
  const statusBadge = useSkillStatusBadge();
  const addMenu = canCreate && (
    <AddSkillMenu
      upload="plugin"
      onUploadPlugin={uploadPlugin}
      onAddMarketplace={addMarketplace}
    />
  );
  // The admin panel also lists the marketplaces that no one adds, so its
  // Marketplaces page has rows with no GitHub marketplace. Without the
  // plugins it lists the GitHub marketplaces only.
  const pluginCounts =
    panel !== "admin" || skills.error
      ? undefined
      : skills.isLoading
        ? "loading"
        : originCounts(entries.map((entry) => entry.skill));
  const showMarketplaces =
    panel === "admin" ||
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

  const adminPageButtons = hasAdminPages && (
    <>
      <Button
        prominence="tertiary"
        icon={SvgCheckSquare}
        onClick={() => navigation.go(pluginAdminPageHref("requests"))}
      >
        {requestsCopy("button", { count: requestCount })}
      </Button>
      <Button
        prominence="tertiary"
        icon={SvgSliders}
        onClick={() => navigation.go(pluginAdminPageHref("policy"))}
      >
        {policyCopy("button")}
      </Button>
    </>
  );

  const modals = (
    <>
      {turnedOn && (
        <PluginTurnOnModal
          plugin={turnedOn}
          onClose={() => setTurnedOn(null)}
        />
      )}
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
  // A saved link can open a creation view after the user lost create:plugins.
  if (creating && canCreate)
    return (
      <UploadPluginFlow
        onClose={() => navigation.go(pluginsHref(panel))}
        page={{ back: <BackLink {...pluginsBack} /> }}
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
        pluginCounts={pluginCounts}
        onViewPlugins={
          panel === "admin"
            ? (source) => {
                setAdminFilters({ ...NO_ADMIN_SKILLS_FILTERS, source });
                navigation.go(pluginsHref(panel));
              }
            : undefined
        }
      />
    );

  if (showsRequests) return <PluginRequestsPage onReviewed={revalidate} />;
  if (showsPolicy) return <PluginPolicyPage />;

  const emptyState = (
    <CustomizeEmpty
      illustration={SvgNoResult}
      title={t("plugins.empty.title")}
      description={t("plugins.empty.description")}
      action={
        <Section
          flexDirection="row"
          justifyContent="center"
          gap={2}
          height="auto"
          wrap
        >
          {canCreate && (
            <Button icon={SvgUploadCloud} onClick={uploadPlugin}>
              {t("plugins.empty.upload")}
            </Button>
          )}
          {/* Only once the list loads empty: no flash for users who already
              have marketplaces. */}
          {canCreate && marketplaceList.marketplaces?.length === 0 && (
            <Button
              prominence="secondary"
              icon={SvgGitHub}
              onClick={addMarketplace}
            >
              {marketplaceCopy("add.menuItem")}
            </Button>
          )}
        </Section>
      }
    />
  );

  if (panel === "admin") {
    return (
      <CustomizeLayout
        tab="plugins"
        icon={ADMIN_ROUTES.PLUGINS.icon}
        description={adminCopy("description")}
        controls={
          <>
            {manageMarketplaces}
            {adminPageButtons}
            {addMenu}
          </>
        }
      >
        {skills.isLoading ? (
          <PageLoader />
        ) : skills.error ? (
          <MessageCard
            variant="error"
            outerPadding={1}
            innerPadding={1}
            title={t("plugins.loadFailed")}
          />
        ) : entries.length === 0 ? (
          emptyState
        ) : (
          <Section gap={1} alignItems="stretch" height="auto">
            {userCounts.failed && (
              <MessageCard
                variant="warning"
                title={adminCopy("usersLoadFailed")}
              />
            )}
            <AdminSkillsTable
              skills={entries.map((entry) => entry.skill)}
              search={{
                value: query,
                onChange: setQuery,
                placeholder: t("search"),
              }}
              filters={adminFilters}
              onFiltersChange={setAdminFilters}
              enablement={enablement}
              noun="plugin"
              emptyState={(filtered) =>
                // The table is empty either because the search or a filter
                // matches no plugin or because there are none.
                entries.length > 0 ? (
                  <CustomizeEmpty
                    illustration={SvgNoResult}
                    title={t("plugins.noMatches.title")}
                    description={t("plugins.noMatches.description")}
                    action={
                      <Button
                        prominence="secondary"
                        onClick={() => {
                          setQuery("");
                          if (filtered)
                            setAdminFilters(NO_ADMIN_SKILLS_FILTERS);
                        }}
                      >
                        {filtered
                          ? t("plugins.noMatches.clearAll")
                          : t("plugins.noMatches.clear")}
                      </Button>
                    }
                  />
                ) : (
                  emptyState
                )
              }
              label={adminCopy("title")}
              userCounts={userCounts.counts}
              onOpen={(skill) => openPlugin(skill.id)}
              onShare={setSharing}
              onUploadVersion={(skill) =>
                navigation.go(uploadPluginVersionHref(skill.id, panel))
              }
              onOpenVersions={(skill) =>
                navigation.go(pluginHref(skill.id, "versions", panel))
              }
            />
          </Section>
        )}
        {modals}
      </CustomizeLayout>
    );
  }

  function card({ skill, state }: MemberPluginEntry): CatalogCard {
    return {
      id: skill.id,
      icon: skillIcon(skill),
      title: skill.name,
      description: skill.description || undefined,
      badge: isPartlySupported(skill.plugin)
        ? t("skills.partlySupported")
        : undefined,
      href: pluginHref(skill.id),
      control: (
        <InstallControl
          state={state}
          status={statusBadge(skill, state)}
          name={skill.name}
          disabled={enablement.isPending(skill.id)}
          onInstall={() => void enablement.setEnabled(skill, true)}
          onUninstall={() => void enablement.setEnabled(skill, false)}
        />
      ),
    };
  }
  // The plugins by section; the search filters them.
  const sections = groupBySection(
    searchItems(entries, query, locale, pluginSearchText),
    (entry) => skillSection(entry.skill),
    locale
  ).map((section) => ({ ...section, items: section.items.map(card) }));
  return (
    <CustomizeCatalog
      tab="plugins"
      query={query}
      onQueryChange={setQuery}
      sections={sections}
      canCreate={canCreate}
      empty={entries.length === 0}
      emptyState={emptyState}
      loading={skills.isLoading}
      error={skills.error ? t("plugins.loadFailed") : false}
      adminLink={isAdmin}
      controls={
        <>
          {manageMarketplaces}
          {addMenu}
        </>
      }
    >
      {modals}
    </CustomizeCatalog>
  );
}
