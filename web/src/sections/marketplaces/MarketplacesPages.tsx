"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, MessageCard } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  SvgMoreHorizontal,
  SvgPlus,
  SvgRefreshCw,
  SvgPackage,
} from "@opal/icons";
import { SvgGitHub } from "@opal/logos";
import {
  useMarketplace,
  type MarketplacesState,
} from "@/lib/marketplaces/hooks";
import type { MarketplaceDetail } from "@/lib/marketplaces/types";
import { marketplaceSource } from "@/lib/marketplaces/utils";
import {
  useInstallationPolicyCopy,
  useRefreshPluginLists,
} from "@/lib/skills/hooks";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import CustomizePanel, {
  type Crumb,
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";
import { AddMarketplaceForm } from "@/sections/marketplaces/AddMarketplaceForm";
import MarketplaceEntries from "@/sections/marketplaces/MarketplaceEntries";
import MarketplaceSyncStatus, {
  useLastSyncCopy,
} from "@/sections/marketplaces/MarketplaceSyncStatus";
import MarketplacesTable, {
  useMarketplaceActions,
} from "@/sections/marketplaces/MarketplacesTable";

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
}

/** The marketplaces of a Plugins page, each view a subpage under Plugins >
 * Marketplaces: the list, the add form, or one marketplace. */
export default function MarketplacesPages({
  view,
  list,
  onView,
  onOpenPlugin,
  onAdded,
}: MarketplacesPagesProps) {
  const t = useTranslations("plugins.marketplaces");
  const pluginsCrumb = useListCrumb("plugins");
  const toList = () => onView({ kind: "list" });
  const trail: Crumb[] = [
    pluginsCrumb,
    { label: t("page.title"), icon: SvgPackage, onClick: toList },
  ];

  if (view.kind === "add")
    return (
      <AddMarketplaceForm
        onClose={toList}
        onAdded={onAdded}
        page={{ trail, label: t("add.menuItem"), icon: SvgPackage }}
      />
    );

  if (view.kind === "detail")
    return (
      <MarketplaceDetailView
        id={view.id}
        list={list}
        trail={trail}
        onRemoved={toList}
        onOpenPlugin={onOpenPlugin}
      />
    );

  return (
    <CustomizePanel
      trail={[pluginsCrumb]}
      icon={SvgPackage}
      title={t("page.title")}
      description={t("page.description")}
      actions={
        <Button icon={SvgPlus} onClick={() => onView({ kind: "add" })}>
          {t("add.menuItem")}
        </Button>
      }
      loading={false}
      error={false}
    >
      <MarketplacesTable
        list={list}
        onOpen={(row) => onView({ kind: "detail", id: row.id })}
      />
    </CustomizePanel>
  );
}

type DetailTabValue = "overview" | "entries";

interface MarketplaceDetailViewProps {
  id: string;
  list: MarketplacesState;
  trail: Crumb[];
  onRemoved: () => void;
  onOpenPlugin: (pluginId: string) => void;
}

function MarketplaceDetailView({
  id,
  list,
  trail,
  onRemoved,
  onOpenPlugin,
}: MarketplaceDetailViewProps) {
  const t = useTranslations("plugins.marketplaces");
  const tabCopy = useTranslations("plugins.member.detail.tabs");
  const { marketplace, error, isLoading, refresh } = useMarketplace(id);
  const refreshPluginLists = useRefreshPluginLists();
  const lastSync = useLastSyncCopy(false);
  const policyCopy = useInstallationPolicyCopy();
  const [tab, setTab] = useState<DetailTabValue>("overview");
  const { busy, syncNow, remove, menu, modals } = useMarketplaceActions(
    async () => {
      await Promise.all([refresh(), list.refresh()]);
      refreshPluginLists();
    },
    onRemoved
  );

  const name = marketplace?.name ?? t("detail.title");
  const menuLabel = t("menu", { name });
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
      trail={trail}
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
            <Button
              prominence="secondary"
              icon={SvgRefreshCw}
              disabled={busy.has(marketplace.id) || marketplace.syncing}
              onClick={() => syncNow(marketplace)}
            >
              {t("sync.now")}
            </Button>
            {/* Wider than other menus: an item has a description. */}
            <Dropdown align="end" width={60}>
              <Dropdown.Trigger asChild>
                <Button
                  prominence="tertiary"
                  icon={SvgMoreHorizontal}
                  aria-label={menuLabel}
                  tooltip={menuLabel}
                />
              </Dropdown.Trigger>
              <Dropdown.Data
                label={menuLabel}
                items={menu(marketplace, true)}
              />
            </Dropdown>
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
