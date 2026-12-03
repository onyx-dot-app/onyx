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
import { useRefreshPluginLists } from "@/lib/skills/hooks";
import CustomizeDetailLayout, {
  DetailOverview,
} from "@/sections/customize/CustomizeDetailLayout";
import CustomizePanel, {
  type Crumb,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";
import { AddMarketplaceForm } from "@/sections/marketplaces/AddMarketplaceForm";
import { useMarketplaceActions } from "@/sections/marketplaces/MarketplaceActions";
import { useMarketplaceFacts } from "@/sections/marketplaces/MarketplaceFacts";
import MarketplaceEntries from "@/sections/marketplaces/MarketplaceEntries";
import MarketplaceSyncStatus from "@/sections/marketplaces/MarketplaceSyncStatus";
import MarketplacesTable from "@/sections/marketplaces/MarketplacesTable";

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

type DetailTab = "overview" | "entries";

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
  const facts = useMarketplaceFacts();
  const [tab, setTab] = useState<DetailTab>("overview");
  const { busy, syncNow, remove, menu, modals } = useMarketplaceActions({
    refresh: async () => {
      await Promise.all([refresh(), list.refresh()]);
      refreshPluginLists();
    },
    onRemoved,
  });

  const name = marketplace?.name ?? t("detail.title");
  return (
    <CustomizeDetailLayout
      trail={trail}
      icon={SvgGitHub}
      title={name}
      url={marketplace ? marketplaceSource(marketplace) : undefined}
      tags={marketplace && <MarketplaceSyncStatus marketplace={marketplace} />}
      actions={
        marketplace?.can_manage
          ? [
              <InstallToggleButton
                key="remove"
                installed
                disabled={busy.has(marketplace.id)}
                onClick={() => remove(marketplace)}
              />,
              <Button
                key="sync"
                prominence="secondary"
                icon={SvgRefreshCw}
                disabled={busy.has(marketplace.id) || marketplace.syncing}
                onClick={() => syncNow(marketplace)}
              >
                {t("sync.now")}
              </Button>,
              <Dropdown key="menu" align="end" width={60}>
                <Dropdown.Trigger asChild>
                  <Button
                    prominence="tertiary"
                    icon={SvgMoreHorizontal}
                    aria-label={t("menu", { name })}
                    tooltip={t("menu", { name })}
                  />
                </Dropdown.Trigger>
                <Dropdown.Data
                  label={t("menu", { name })}
                  items={menu(marketplace, { besideButtons: true })}
                />
              </Dropdown>,
            ]
          : undefined
      }
      loading={isLoading}
      error={error ? t("detail.loadFailed") : false}
      tabs={
        marketplace
          ? [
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
                    <DetailOverview facts={facts(marketplace)} />
                  </Section>
                ),
              },
              {
                value: "entries",
                label: t("detail.entries", {
                  count: marketplace.entries.length,
                }),
                content: (
                  <MarketplaceEntries
                    marketplace={marketplace}
                    onOpenPlugin={onOpenPlugin}
                  />
                ),
              },
            ]
          : null
      }
      tab={tab}
      onTabChange={setTab}
    >
      {modals}
    </CustomizeDetailLayout>
  );
}
