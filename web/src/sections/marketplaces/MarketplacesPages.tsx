"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { MessageCard } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgPackage } from "@opal/icons";
import { FetchError, isNotFoundError } from "@/lib/fetcher";
import { usePanel } from "@/lib/customize/hooks";
import { marketplacesHref } from "@/lib/customize/paths";
import {
  useMarketplace,
  useMarketplaceTitle,
  type MarketplacesState,
} from "@/lib/marketplaces/hooks";
import type {
  MarketplaceDetail,
  MarketplaceSummary,
} from "@/lib/marketplaces/types";
import {
  useInstallationPolicyCopy,
  useRefreshPluginLists,
} from "@/lib/skills/hooks";
import SvgEmpty from "@opal/illustrations/empty";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import { CustomizeEmpty } from "@/sections/customize/CustomizeList";
import CustomizePanel, {
  type CreatePageChrome,
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useListBack, useListCrumb } from "@/sections/customize/useListCrumb";
import { AddMarketplaceForm } from "@/sections/marketplaces/AddMarketplaceForm";
import MarketplaceEntries from "@/sections/marketplaces/MarketplaceEntries";
import MarketplaceSyncStatus, {
  useLastSyncCopy,
} from "@/sections/marketplaces/MarketplaceSyncStatus";
import MarketplacesTable, {
  useMarketplaceActions,
} from "@/sections/marketplaces/MarketplacesTable";
import { useCanCreatePlugins } from "@/lib/plugins/hooks";

const SYNC_ON_PUSH_TEXT = {
  off: "detail.syncOnPushOff",
  waiting: "detail.syncOnPushWaiting",
  unreachable: "detail.syncOnPushUnreachable",
  on: "detail.syncOnPushOn",
} as const satisfies Record<MarketplaceSummary["sync_on_push"], string>;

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

/** The marketplaces of a Plugins page, each view a subpage under the trail
 * Plugins › Marketplaces: the list, and the add form or one marketplace. */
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
  const pluginsCrumb = useListCrumb("plugins");
  const pluginsBack = useListBack("plugins");
  const panel = usePanel();
  const toList = () => onView({ kind: "list" });
  // In Customize the pages sit under the trail Plugins › Marketplaces. In
  // Admin each has a link back up, as admin Plugins' Requests and Policy do.
  const chrome: CreatePageChrome =
    panel === "admin"
      ? {
          back: { href: marketplacesHref(panel), title: t("page.title") },
        }
      : {
          trail: [
            pluginsCrumb,
            { label: t("page.title"), href: marketplacesHref(panel) },
          ],
        };

  if (view.kind === "add" && canCreate)
    return (
      <AddMarketplaceForm onClose={toList} onAdded={onAdded} page={chrome} />
    );

  if (view.kind === "detail")
    return (
      <MarketplaceDetailView
        id={view.id}
        list={list}
        chrome={chrome}
        onRemoved={toList}
        onOpenPlugin={onOpenPlugin}
      />
    );

  return (
    <CustomizePanel
      {...(panel === "admin"
        ? { back: pluginsBack, icon: SvgPackage }
        : { trail: [pluginsCrumb] })}
      title={t("page.title")}
      description={t(
        pluginCounts ? "page.descriptionWithLibraries" : "page.description"
      )}
      header={{
        primary: canCreate
          ? {
              label: t("add.menuItem"),
              onClick: () => onView({ kind: "add" }),
            }
          : undefined,
      }}
      loading={pluginCounts === "loading"}
      error={false}
    >
      {/* With no row that no one adds, an empty list has nothing to show. */}
      {!pluginCounts && !list.error && list.marketplaces?.length === 0 ? (
        <CustomizeEmpty
          illustration={SvgEmpty}
          title={t("empty.title")}
          description={t(canCreate ? "empty.description" : "empty.readOnly")}
        />
      ) : (
        <MarketplacesTable
          list={list}
          onOpen={(row) => onView({ kind: "detail", id: row.id })}
          pluginCounts={pluginCounts === "loading" ? undefined : pluginCounts}
          onViewPlugins={onViewPlugins}
        />
      )}
    </CustomizePanel>
  );
}

type DetailTabValue = "overview" | "entries";

interface MarketplaceDetailViewProps {
  id: string;
  list: MarketplacesState;
  /** The way up: the trail Plugins › Marketplaces, or a link back. */
  chrome: CreatePageChrome;
  onRemoved: () => void;
  onOpenPlugin: (pluginId: string) => void;
}

function MarketplaceDetailView({
  id,
  list,
  chrome,
  onRemoved,
  onOpenPlugin,
}: MarketplaceDetailViewProps) {
  const t = useTranslations("plugins.marketplaces");
  const tabCopy = useTranslations("plugins.member.detail.tabs");
  const headerCopy = useTranslations("customize.detail.header");
  const detailCopy = useTranslations("customize.detail");
  const { marketplace, error, isLoading, refresh } = useMarketplace(id);
  // A malformed id is refused (422), an unknown one is not found: both are
  // a marketplace that is not there.
  const gone =
    isNotFoundError(error) ||
    (error instanceof FetchError && error.status === 422);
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
              {
                label: t("detail.syncOnPush"),
                value: t(SYNC_ON_PUSH_TEXT[marketplace.sync_on_push]),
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
      {...chrome}
      title={name}
      status={
        marketplace && <MarketplaceSyncStatus marketplace={marketplace} />
      }
      header={
        marketplace?.can_manage
          ? {
              // Delete removes the marketplace and its plugins for everyone.
              remove: {
                label: headerCopy("delete", { kind: "marketplace" }),
                disabled: busy.has(marketplace.id),
                onClick: () => remove(marketplace),
              },
              overflow: {
                label: menuLabel,
                items: menu(marketplace, true),
                width: 60,
              },
              secondary: canSync
                ? {
                    label: t("sync.now"),
                    disabled: busy.has(marketplace.id) || marketplace.syncing,
                    onClick: () => syncNow(marketplace),
                  }
                : undefined,
            }
          : undefined
      }
      loading={isLoading}
      notFound={gone && detailCopy("notFoundMessage", { kind: "marketplace" })}
      error={error && !gone ? t("detail.loadFailed") : false}
      tabs={tabs}
      tab={tab}
      onTabChange={setTab}
    >
      {modals}
    </CustomizePanel>
  );
}
