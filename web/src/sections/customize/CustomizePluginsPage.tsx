"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Button,
  MessageCard,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { Section } from "@opal/layouts";
import {
  SvgCheckSquare,
  SvgOrganization,
  SvgPackage,
  SvgSettings,
  SvgShare,
  SvgSliders,
  SvgTrash,
  SvgUploadCloud,
  SvgXCircle,
} from "@opal/icons";
import { PageLoader } from "@opal/loaders";
import { SvgGitHub } from "@opal/logos";
import { useNavigation, useParams, useSearchParams } from "@opal/navigation";
import { searchItems } from "@/lib/customize/catalog";
import { pluginSearchText } from "@/lib/customize/plugins";
import { originCounts } from "@/lib/customize/sources";
import {
  usePanel,
  usePluginEntries,
  useSkillManageLinks,
} from "@/lib/customize/hooks";
import { placeItem } from "@/lib/customize/placement";
import {
  createPluginHref,
  marketplacesHref,
  pluginAdminPageHref,
  pluginHref,
  pluginsHref,
  uploadPluginVersionHref,
  CUSTOMIZE_SUBVIEW_PARAMS,
} from "@/lib/customize/paths";
import MemberPluginDetailPage from "@/sections/plugins/MemberPluginDetailPage";
import { isCustomSkill } from "@/lib/plugins/directory";
import {
  usePluginDelete,
  usePluginEnablement,
  usePluginUserCounts,
  useRefreshPluginLists,
  useReviewRequests,
} from "@/lib/skills/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { useMarketplaceAdded, useMarketplaces } from "@/lib/marketplaces/hooks";
import { needsAttention } from "@/lib/plugins/needs";
import { isPartlySupported, pluginUnsupported } from "@/lib/plugins/support";
import type { CustomSkill, Skill } from "@/lib/skills/types";
import { useUser } from "@/providers/UserProvider";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import AddSkillMenu from "@/sections/customize/AddSkillMenu";
import {
  CustomizeEmpty,
  CustomizeCatalog,
  InstallControl,
  useCatalogQuery,
  type PlacedCard,
} from "@/sections/customize/CustomizeList";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import { skillIcon } from "@/sections/customize/skillIcon";
import MarketplacesPages, {
  marketplacesViewParam,
  parseMarketplacesView,
  type MarketplacesView,
} from "@/sections/marketplaces/MarketplacesPages";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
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

/** The Plugins tab: Your plugins, From your organization and From Onyx, and
 * the section pages (`?section=`). The admin panel lists every plugin the
 * admin sees in one table. A plugin, the marketplaces, the upload and the
 * admin panel's requests and policy are subpages. */
export default function CustomizePluginsPage() {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const panel = usePanel();
  const params = useParams<{ pluginId?: string }>();
  const openId = params.pluginId ?? null;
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
  // The share dialog, as Share or as Move or Request for organization.
  const [sharing, setSharing] = useState<{
    skill: CustomSkill;
    toOrganization: boolean;
  } | null>(null);
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const [deleting, setDeleting] = useState<Skill | null>(null);
  const deleteModal = useCreateModal();
  const deletion = usePluginDelete({ noun: "plugin" });
  const removeCopy = useTranslations("plugins.member.detail.remove");
  const placementCopy = useTranslations("customize.catalog.placement");
  const manageLinks = useSkillManageLinks();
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
  // Manage for a user who may change the organization's marketplaces, even
  // before one exists, or who owns one.
  const marketplacesLabel = t(
    isOrganizationManager ||
      marketplaceList.marketplaces?.some(
        (marketplace) => marketplace.can_manage
      )
      ? "plugins.manageMarketplaces"
      : "plugins.viewMarketplaces"
  );
  const addMenu = canCreate && (
    <AddSkillMenu
      upload="plugin"
      onUploadPlugin={uploadPlugin}
      onAddMarketplace={addMarketplace}
      // The admin header has its own Marketplaces button.
      marketplaces={
        panel === "customize"
          ? {
              label: marketplacesLabel,
              onOpen: () => openMarketplaces({ kind: "list" }),
            }
          : undefined
      }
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
  const adminMarketplaces = showMarketplaces && (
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

  const requestsButton = hasAdminPages && (
    <Button
      prominence="tertiary"
      icon={SvgCheckSquare}
      onClick={() => navigation.go(pluginAdminPageHref("requests"))}
    >
      {requestsCopy("button", { count: requestCount })}
    </Button>
  );
  const policyButton = hasAdminPages && (
    <Button
      prominence="tertiary"
      icon={SvgSliders}
      onClick={() => navigation.go(pluginAdminPageHref("policy"))}
    >
      {policyCopy("button")}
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
      {sharing && (
        <ShareSkillModal
          mode="edit"
          skillId={sharing.skill.id}
          fallbackTitle={sharing.skill.name}
          toOrganization={sharing.toOrganization}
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
        page={{ trail: [pluginsCrumb] }}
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
        description={adminCopy("description")}
        controls={
          <>
            {requestsButton}
            {adminMarketplaces}
            {policyButton}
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
              onShare={(skill) => setSharing({ skill, toOrganization: false })}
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

  function placedPlugin(skill: Skill): PlacedCard | null {
    // An in-flight add or remove moves the row at once.
    const shown = { ...skill, enabled: enablement.enabledOf(skill) };
    const placement = placeItem({ kind: "plugin", skill: shown });
    if (!placement) return null;
    const links = manageLinks(skill, placement);
    const own = placement.source.kind === "you";
    const menu: DropdownMenuItem[] = [
      ...(own && !skill.marketplace?.personal && isCustomSkill(skill)
        ? [
            {
              kind: "action" as const,
              id: "share",
              icon: SvgShare,
              title: placementCopy("actions.share"),
              onSelect: () => setSharing({ skill, toOrganization: false }),
            },
          ]
        : []),
      ...(links.moveLabel && isCustomSkill(skill)
        ? [
            {
              kind: "action" as const,
              id: "move",
              icon: SvgOrganization,
              title: links.moveLabel,
              // The share dialog holds the organization's access.
              onSelect: () => setSharing({ skill, toOrganization: true }),
            },
          ]
        : []),
      ...(links.admin
        ? [
            {
              kind: "action" as const,
              id: "admin",
              icon: SvgSettings,
              title: links.admin.label,
              onSelect: () => links.admin && navigation.go(links.admin.href),
            },
          ]
        : []),
      ...(links.marketplace
        ? [
            {
              kind: "action" as const,
              id: "marketplace",
              icon: SvgPackage,
              title: links.marketplace.label,
              onSelect: () =>
                links.marketplace && navigation.go(links.marketplace.href),
            },
          ]
        : []),
      ...(placement.removable
        ? [
            {
              kind: "action" as const,
              id: "remove",
              icon: SvgXCircle,
              title: placementCopy("actions.disable"),
              disabled: enablement.isPending(skill.id),
              onSelect: () => void enablement.setEnabled(skill, false),
            },
          ]
        : []),
      // A Required item cannot be turned off: the item says why.
      ...(placement.notes.some((note) => note.kind === "required")
        ? [
            {
              kind: "action" as const,
              id: "required",
              icon: SvgXCircle,
              title: placementCopy("actions.disable"),
              disabled: true,
              tooltip: placementCopy("requiredByOrganization", {
                kind: "plugin",
              }),
              onSelect: () => undefined,
            },
          ]
        : []),
      // Only a Personal plugin can be deleted here; Admin deletes the
      // organization's.
      ...(own
        ? [
            {
              kind: "action" as const,
              id: "delete",
              icon: SvgTrash,
              title: placementCopy("actions.delete"),
              danger: true,
              onSelect: () => {
                setDeleting(skill);
                deleteModal.toggle(true);
              },
            },
          ]
        : []),
    ];
    const unsupported =
      skill.plugin && isPartlySupported(skill.plugin)
        ? pluginUnsupported(skill.plugin)
        : null;
    // The line starts with what the plugin holds.
    const contents = (
      [
        ["skills", skill.plugin?.skills.length ?? 0],
        ["integrations", skill.plugin?.needs.length ?? 0],
        ["hooks", skill.plugin?.hooks.length ?? 0],
      ] as const
    )
      .filter(([, count]) => count > 0)
      .map(([part, count]) => t(`plugins.contents.${part}`, { count }));
    return {
      placement,
      linePrefix:
        contents.length > 0
          ? contents.reduce((start, end) =>
              placementCopy("join", { start, end })
            )
          : undefined,
      card: {
        id: skill.id,
        icon: skillIcon(skill),
        title: skill.name,
        description: skill.description || undefined,
        badge: unsupported ? t("skills.partlySupported") : undefined,
        badgeTooltip: unsupported
          ? t("skills.partlySupportedTooltip", {
              parts: new Intl.ListFormat(locale, {
                type: "disjunction",
              }).format([
                ...unsupported.parts.map((part) =>
                  t(`skills.unsupported.${part}`)
                ),
                ...(unsupported.localServers > 0
                  ? [
                      t("skills.unsupported.localServers", {
                        count: unsupported.localServers,
                      }),
                    ]
                  : []),
                ...(unsupported.remoteServers > 0
                  ? [
                      t("skills.unsupported.remoteServers", {
                        count: unsupported.remoteServers,
                      }),
                    ]
                  : []),
                ...(unsupported.skippedHooks > 0
                  ? [
                      t("skills.unsupported.skippedHooks", {
                        count: unsupported.skippedHooks,
                      }),
                    ]
                  : []),
              ]),
            })
          : undefined,
        href: pluginHref(skill.id),
        control: (
          <InstallControl
            id={skill.id}
            name={skill.name}
            verb="add"
            placement={placement}
            onPrimary={
              placement.primary === "add"
                ? () => void enablement.setEnabled(skill, true)
                : undefined
            }
            menu={menu}
            disabled={enablement.isPending(skill.id)}
          />
        ),
      },
    };
  }

  const rows = searchItems(entries, query, locale, pluginSearchText).flatMap(
    ({ skill }) => {
      const placed = placedPlugin(skill);
      return placed ? [placed] : [];
    }
  );
  return (
    <CustomizeCatalog
      tab="plugins"
      query={query}
      onQueryChange={setQuery}
      rows={rows}
      marketplaces={entries.flatMap(({ skill }) =>
        skill.marketplace ? [skill.marketplace] : []
      )}
      empty={entries.length === 0}
      emptyState={emptyState}
      loading={skills.isLoading}
      error={skills.error ? t("plugins.loadFailed") : false}
      adminLink={isAdmin}
      controls={
        addMenu ||
        (showMarketplaces && (
          <Button
            prominence="tertiary"
            icon={SvgPackage}
            onClick={() => openMarketplaces({ kind: "list" })}
          >
            {marketplacesLabel}
          </Button>
        ))
      }
    >
      {modals}
      <deleteModal.Provider>
        {deleting && (
          <ConfirmEntityModal
            danger
            entityType={removeCopy("entityType")}
            entityName={deleting.name}
            additionalDetails={removeCopy("description")}
            actionButtonText={removeCopy(
              deletion.deleting ? "pending" : "submit"
            )}
            onClose={() => {
              if (!deletion.deleting) deleteModal.toggle(false);
            }}
            onSubmit={() =>
              void deletion.remove(deleting).then((deleted) => {
                if (deleted) deleteModal.toggle(false);
              })
            }
          />
        )}
      </deleteModal.Provider>
    </CustomizeCatalog>
  );
}
