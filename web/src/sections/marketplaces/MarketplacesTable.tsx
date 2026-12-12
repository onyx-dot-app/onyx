"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Badge,
  Button,
  type DropdownMenuItem,
  type DropdownMenuRow,
  MessageCard,
  Text,
  type TableColumn,
  useCreateModal,
} from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import {
  SvgArrowUpRight,
  SvgRefreshCw,
  SvgUserSync,
  SvgUsers,
  SvgXCircle,
} from "@opal/icons";
import { SvgGitHub } from "@opal/logos";
import { searchItems } from "@/lib/customize/catalog";
import { fetchErrorDetail } from "@/lib/fetcher";
import {
  replaceMarketplaceLogin,
  syncMarketplace,
} from "@/lib/marketplaces/api";
import {
  useMarketplaceTitle,
  type MarketplacesState,
} from "@/lib/marketplaces/hooks";
import type {
  MarketplaceDetail,
  MarketplaceSummary,
} from "@/lib/marketplaces/types";
import {
  marketplaceSource,
  marketplaceSyncState,
} from "@/lib/marketplaces/utils";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import MarketplaceDefaultAccessModal from "@/sections/marketplaces/MarketplaceDefaultAccessModal";
import { SYNC_STATE_COLOR } from "@/sections/marketplaces/MarketplaceSyncStatus";
import RemoveMarketplaceModal from "@/sections/marketplaces/RemoveMarketplaceModal";

/** Sync, default access, login and remove for the marketplaces a user manages.
 * Render `modals` once. `canSync`: the user holds create:plugins, which a
 * sync needs because it can add plugins. */
export function useMarketplaceActions(
  refresh: () => Promise<void>,
  canSync: boolean,
  onRemoved?: () => void
) {
  const t = useTranslations("plugins.marketplaces");
  const marketplaceTitle = useMarketplaceTitle();
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [defaultTarget, setDefaultTarget] = useState<MarketplaceSummary | null>(
    null
  );
  const [removeTarget, setRemoveTarget] = useState<MarketplaceSummary | null>(
    null
  );
  const removeModal = useCreateModal();

  async function act(
    row: MarketplaceSummary,
    call: (id: string) => Promise<MarketplaceDetail>,
    success: string,
    failure: string,
    warning?: (detail: MarketplaceDetail) => string | null
  ) {
    setBusy((current) => new Set(current).add(row.id));
    try {
      const detail = await call(row.id);
      await refresh();
      const caution = warning?.(detail) ?? null;
      if (caution) toast.warning(caution);
      else toast.success(success);
    } catch (caught) {
      toast.error(fetchErrorDetail(caught) ?? failure);
    } finally {
      setBusy((current) => {
        const next = new Set(current);
        next.delete(row.id);
        return next;
      });
    }
  }

  function syncNow(row: MarketplaceSummary) {
    void act(
      row,
      syncMarketplace,
      t("sync.requested", { name: marketplaceTitle(row) }),
      t("sync.failed")
    );
  }

  function remove(row: MarketplaceSummary) {
    setRemoveTarget(row);
    removeModal.toggle(true);
  }

  /** `besideButtons` leaves out Sync now and Remove, which then show as
   * buttons beside the menu. */
  function menu(
    row: MarketplaceSummary,
    besideButtons = false
  ): DropdownMenuItem[] {
    const disabled = busy.has(row.id);
    const items: DropdownMenuRow[] = [];
    if (!besideButtons && canSync)
      items.push({
        kind: "action",
        id: "sync",
        icon: SvgRefreshCw,
        title: t("sync.now"),
        disabled: disabled || row.syncing,
        onSelect: () => syncNow(row),
      });
    if (row.scope === "company")
      items.push({
        kind: "action",
        id: "default-access",
        icon: SvgUsers,
        title: t("defaultAccess.title"),
        disabled,
        onSelect: () => setDefaultTarget(row),
      });
    items.push({
      kind: "action",
      id: "replace-login",
      icon: SvgUserSync,
      title: t("replaceLogin.label"),
      description: t("replaceLogin.description"),
      disabled,
      onSelect: () =>
        void act(
          row,
          replaceMarketplaceLogin,
          t("replaceLogin.done", { name: marketplaceTitle(row) }),
          t("replaceLogin.failed"),
          (detail) =>
            detail.login_has_github
              ? null
              : t("replaceLogin.doneWithoutGithub", {
                  name: marketplaceTitle(row),
                })
        ),
    });
    const groups: DropdownMenuItem[] = [{ kind: "group", items }];
    if (!besideButtons)
      groups.push({
        kind: "group",
        items: [
          {
            kind: "action",
            id: "remove",
            icon: SvgXCircle,
            title: t("remove.label"),
            danger: true,
            disabled,
            onSelect: () => remove(row),
          },
        ],
      });
    return groups;
  }

  const modals = (
    <>
      {defaultTarget && (
        <MarketplaceDefaultAccessModal
          marketplace={defaultTarget}
          onClose={() => setDefaultTarget(null)}
          onSaved={() => {
            setDefaultTarget(null);
            void refresh();
          }}
        />
      )}
      <removeModal.Provider>
        {removeTarget && (
          <RemoveMarketplaceModal
            marketplace={removeTarget}
            onClose={() => removeModal.toggle(false)}
            onRemoved={() => {
              removeModal.toggle(false);
              setRemoveTarget(null);
              void refresh();
              onRemoved?.();
            }}
          />
        )}
      </removeModal.Provider>
    </>
  );

  return { busy, syncNow, remove, menu, modals };
}

interface MarketplacesTableProps {
  /** The page's one subscription, so a sync refreshes the skill lists once. */
  list: MarketplacesState;
  onOpen: (marketplace: MarketplaceSummary) => void;
  /** The user holds create:plugins, so Sync now shows. */
  canSync: boolean;
}

export default function MarketplacesTable({
  list,
  onOpen,
  canSync,
}: MarketplacesTableProps) {
  const t = useTranslations("plugins.marketplaces");
  const tableCopy = useTranslations("skills.adminTable");
  const marketplaceTitle = useMarketplaceTitle();
  const locale = useLocale();
  const { marketplaces, error, isLoading, refresh } = list;
  const { busy, syncNow, menu, modals } = useMarketplaceActions(async () => {
    await refresh();
  }, canSync);
  const columns: TableColumn<MarketplaceSummary>[] = [
    {
      kind: "data",
      field: "name",
      title: t("columns.marketplace"),
      weight: 50,
      cell: (_name, row) => {
        const source = marketplaceSource(row);
        // The Attention cards give the reason only for rows the user manages.
        const failure =
          !row.can_manage && marketplaceSyncState(row) === "failed"
            ? row.last_error
            : null;
        return (
          <AdminNameCell
            icon={SvgGitHub}
            title={marketplaceTitle(row)}
            // The source repeats the name of a marketplace named after its repository.
            description={failure ?? (source === row.name ? undefined : source)}
            descriptionOverflowTooltip={false}
          />
        );
      },
    },
    {
      kind: "display",
      id: "items",
      title: t("columns.items"),
      width: { weight: 15 },
      cell: (row) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
          {t("items", { count: row.plugin_count })}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "sync",
      title: t("columns.sync"),
      width: { weight: 20 },
      cell: (row) => (
        <Badge
          size={6}
          title={t(`sync.state.${marketplaceSyncState(row)}`)}
          color={SYNC_STATE_COLOR[marketplaceSyncState(row)]}
        />
      ),
    },
    {
      kind: "actions",
      showColumnVisibility: false,
      showSorting: false,
      cell: (row) =>
        row.can_manage ? (
          <MoreMenu
            label={t("menu", { name: marketplaceTitle(row) })}
            items={[
              {
                kind: "action",
                id: "open",
                icon: SvgArrowUpRight,
                title: tableCopy("viewDetails"),
                onSelect: () => onOpen(row),
              },
              ...menu(row),
            ]}
          />
        ) : null,
    },
  ];
  const [query, setQuery] = useState("");
  if (isLoading)
    return (
      <Section height="auto" className="min-h-20">
        <IconLoader />
      </Section>
    );
  if (error)
    return (
      <MessageCard
        variant="error"
        outerPadding={1}
        innerPadding={1}
        title={t("loadFailed")}
        description={fetchErrorDetail(error) ?? undefined}
      />
    );
  const rows = marketplaces ?? [];
  const shownRows = [
    ...searchItems(rows, query, locale, (row) =>
      [marketplaceTitle(row), marketplaceSource(row)].join("\n")
    ),
  ];
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      {rows
        .filter(
          (row) => row.can_manage && marketplaceSyncState(row) === "failed"
        )
        .map((row) => (
          <MessageCard
            key={row.id}
            variant="error"
            outerPadding={1}
            innerPadding={1}
            title={t("attention.failedTitle", { name: marketplaceTitle(row) })}
            description={row.last_error ?? undefined}
            rightChildren={
              canSync && (
                <Button
                  prominence="secondary"
                  size="sm"
                  icon={SvgRefreshCw}
                  disabled={busy.has(row.id)}
                  onClick={() => syncNow(row)}
                >
                  {t("sync.now")}
                </Button>
              )
            }
          />
        ))}
      <AdminTable
        label={t("tableLabel")}
        items={shownRows}
        search={{
          value: query,
          onChange: setQuery,
          placeholder: t("search"),
        }}
        columns={columns}
        getRowId={(row) => row.id}
        onRowClick={onOpen}
        getRowLabel={(row) => t("open", { name: marketplaceTitle(row) })}
      />
      {modals}
    </Section>
  );
}
