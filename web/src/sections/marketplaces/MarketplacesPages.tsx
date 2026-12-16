"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import MoreMenu from "@/sections/customize/MoreMenu";
import { Section } from "@opal/layouts";
import { SvgPackage, SvgPlus, SvgRefreshCw } from "@opal/icons";
import { SvgGitHub } from "@opal/logos";
import { usePanel } from "@/lib/customize/hooks";
import { marketplacesHref } from "@/lib/customize/paths";
import {
  useMarketplace,
  useMarketplaceTitle,
  type MarketplacesState,
} from "@/lib/marketplaces/hooks";
import type { MarketplaceDetail } from "@/lib/marketplaces/types";
import { marketplaceSource } from "@/lib/marketplaces/utils";
import {
  useInstallationPolicyCopy,
  useRefreshPluginLists,
} from "@/lib/skills/hooks";
import {
  BackLink,
  DetailOverview,
} from "@/sections/customize/CustomizeDetailLayout";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useListBack } from "@/sections/customize/useListCrumb";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";
import { AddMarketplaceForm } from "@/sections/marketplaces/AddMarketplaceForm";
import MarketplaceEntries from "@/sections/marketplaces/MarketplaceEntries";
import MarketplaceSyncStatus, {
  useLastSyncCopy,
} from "@/sections/marketplaces/MarketplaceSyncStatus";
import MarketplacesTable, {
  useMarketplaceActions,
} from "@/sections/marketplaces/MarketplacesTable";
import { useCanCreatePlugins } from "@/lib/plugins/hooks";

export type MarketplacesView =
  | { kind: "list" }
  | { kind: "add" }
  | { kind: "detail"; id: string };

/** The view of the `marketplaces` search parameter; null when it is absent. */
export function parseMarketplacesView(
  value: string | null
): MarketplacesView | null {
  if (value === null) return null;
  if (value === "") return { kind: "list" };
  if (value === "new") return { kind: "add" };
  return { kind: "detail", id: value };
}

/** The value of the `marketplaces` search parameter for a view. */
export function marketplacesViewParam(view: MarketplacesView): string {
  return view.kind === "list" ? "" : view.kind === "add" ? "new" : view.id;
}

interface MarketplacesPagesProps {
  view: MarketplacesView;
  /** The page's one subscription, so a sync refreshes the skill lists once. */
  list: MarketplacesState;
  onView: (view: MarketplacesView) => void;
  onOpenPlugin: (pluginId: string) => void;
  onAdded: (marketplace: MarketplaceDetail) => void;
  /** How many plugins the Plugins table lists for each value of its
   * marketplace filter, for a list that also has the marketplaces that no one
   * adds. `"loading"` while the plugins load. */
  pluginCounts?: ReadonlyMap<string, number> | "loading";
  /** Opens the Plugins table on one value of its marketplace filter. */
  onViewPlugins?: (filter: string) => void;
}

/** The marketplaces of a Plugins page, each view a subpage: the list, with a
 * link back to Plugins, and the add form or one marketplace, with a link
 * back to the list. */
export default function MarketplacesPages({
  view,
  list,
  onView,
  onOpenPlugin,
  onAdded,
  pluginCounts,
  onViewPlugins,
}: MarketplacesPagesProps) {
  const canCreate = useCanCreatePlugins();
  const t = useTranslations("plugins.marketplaces");
  const pluginsBack = useListBack("plugins");
  const panel = usePanel();
  const toList = () => onView({ kind: "list" });
  const listBack = (
    <BackLink to={marketplacesHref(panel)} label={t("page.title")} />
  );

  if (view.kind === "add" && canCreate)
    return (
      <AddMarketplaceForm
        onClose={toList}
        onAdded={onAdded}
        page={{ back: listBack }}
      />
    );

  if (view.kind === "detail")
    return (
      <MarketplaceDetailView
        id={view.id}
        list={list}
        back={listBack}
        onRemoved={toList}
        onOpenPlugin={onOpenPlugin}
      />
    );

  return (
    <CustomizePanel
      back={<BackLink {...pluginsBack} />}
      icon={SvgPackage}
      title={t("page.title")}
      description={t(
        pluginCounts ? "page.descriptionWithLibraries" : "page.description"
      )}
      actions={
        canCreate && (
          <Button icon={SvgPlus} onClick={() => onView({ kind: "add" })}>
            {t("add.menuItem")}
          </Button>
        )
      }
      loading={pluginCounts === "loading"}
      error={false}
    >
      <MarketplacesTable
        list={list}
        onOpen={(row) => onView({ kind: "detail", id: row.id })}
        pluginCounts={pluginCounts === "loading" ? undefined : pluginCounts}
        onViewPlugins={onViewPlugins}
      />
    </CustomizePanel>
  );
}

type DetailTabValue = "overview" | "entries";

interface MarketplaceDetailViewProps {
  id: string;
  list: MarketplacesState;
  /** The link back to the marketplaces list. */
  back: ReactNode;
  onRemoved: () => void;
  onOpenPlugin: (pluginId: string) => void;
}

function MarketplaceDetailView({
  id,
  list,
  back,
  onRemoved,
  onOpenPlugin,
}: MarketplaceDetailViewProps) {
  const t = useTranslations("plugins.marketplaces");
  const tabCopy = useTranslations("plugins.member.detail.tabs");
  const { marketplace, error, isLoading, refresh } = useMarketplace(id);
  const refreshPluginLists = useRefreshPluginLists();
  const lastSync = useLastSyncCopy(false);
  const marketplaceTitle = useMarketplaceTitle();
  const policyCopy = useInstallationPolicyCopy();
  const [tab, setTab] = useState<DetailTabValue>("overview");
  const { busy, canSync, syncNow, remove, menu, modals } =
    useMarketplaceActions(async () => {
      await Promise.all([refresh(), list.refresh()]);
      refreshPluginLists();
    }, onRemoved);

  const name = marketplace ? marketplaceTitle(marketplace) : t("detail.title");
  const menuLabel = t("menu", { name });
  const menuItems = marketplace ? menu(marketplace, true) : [];
  const tabs: DetailTab<DetailTabValue>[] | undefined = marketplace && [
    {
      value: "overview",
      label: tabCopy("overview"),
      content: (
        <Section gap={2} alignItems="stretch" height="auto">
          {marketplace.last_error && (
            <MessageCard
              variant="error"
              outerPadding={1}
              innerPadding={1}
              title={t("attention.failedTitle", { name })}
              description={marketplace.last_error}
            />
          )}
          <DetailOverview
            facts={[
              {
                label: t("source.repository"),
                value: marketplace.repository,
                copy: {
                  text: `https://github.com/${marketplace.repository}`,
                  label: t("copyLink"),
                },
                mono: true,
              },
              {
                label: t("source.folder"),
                value: marketplace.folder ?? t("source.root"),
                mono: marketplace.folder !== null,
              },
              {
                label: t("source.ref"),
                value: marketplace.ref ?? t("source.defaultBranch"),
                mono: marketplace.ref !== null,
              },
              !!marketplace.last_synced_revision && {
                label: t("source.commit"),
                value: marketplace.last_synced_revision.slice(0, 12),
                mono: true,
              },
              {
                label: t("detail.scope"),
                value: t(`scope.${marketplace.scope}`),
              },
              !!marketplace.default_installation_policy && {
                label: t("defaultAccess.title"),
                value: policyCopy.label(
                  marketplace.default_installation_policy
                ),
              },
              {
                label: t("detail.login"),
                value: marketplace.login_user?.email ?? t("detail.noLogin"),
              },
              {
                label: t("detail.lastSync"),
                value: lastSync(marketplace),
              },
            ]}
          />
        </Section>
      ),
    },
    {
      value: "entries",
      label: t("detail.entries", { count: marketplace.entries.length }),
      content: (
        <MarketplaceEntries
          marketplace={marketplace}
          onOpenPlugin={onOpenPlugin}
        />
      ),
    },
  ];
  return (
    <CustomizePanel
      back={back}
      icon={SvgGitHub}
      title={name}
      url={marketplace ? marketplaceSource(marketplace) : undefined}
      status={
        marketplace && <MarketplaceSyncStatus marketplace={marketplace} />
      }
      actions={
        marketplace?.can_manage && (
          <>
            <InstallToggleButton
              installed
              disabled={busy.has(marketplace.id)}
              onClick={() => remove(marketplace)}
            />
            {canSync && (
              <Button
                prominence="secondary"
                icon={SvgRefreshCw}
                disabled={busy.has(marketplace.id) || marketplace.syncing}
                onClick={() => syncNow(marketplace)}
              >
                {t("sync.now")}
              </Button>
            )}
            {menuItems.length > 0 && (
              <MoreMenu header width={60} label={menuLabel} items={menuItems} />
            )}
          </>
        )
      }
      loading={isLoading}
      error={error ? t("detail.loadFailed") : false}
      tabs={tabs}
      tab={tab}
      onTabChange={setTab}
    >
      {modals}
    </CustomizePanel>
  );
}
