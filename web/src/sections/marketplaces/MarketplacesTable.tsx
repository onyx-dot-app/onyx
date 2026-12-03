"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";
import {
  Badge,
  Button,
  Dropdown,
  MessageCard,
  Text,
  type TableColumn,
} from "@opal/components";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import { Section } from "@opal/layouts";
import { SvgGitHub } from "@opal/logos";
import { IconLoader } from "@opal/loaders";
import { SvgArrowUpRight, SvgMoreHorizontal, SvgRefreshCw } from "@opal/icons";
import { fetchErrorDetail } from "@/lib/fetcher";
import type { MarketplacesState } from "@/lib/marketplaces/hooks";
import type { MarketplaceSummary } from "@/lib/marketplaces/types";
import {
  marketplaceSource,
  marketplaceSyncState,
} from "@/lib/marketplaces/utils";
import { useMarketplaceActions } from "@/sections/marketplaces/MarketplaceActions";
import { SYNC_STATE_COLOR } from "@/sections/marketplaces/MarketplaceSyncStatus";

interface AttentionProps {
  marketplaces: MarketplaceSummary[];
  busy: ReadonlySet<string>;
  onSync: (marketplace: MarketplaceSummary) => void;
}

function Attention({ marketplaces, busy, onSync }: AttentionProps) {
  const t = useTranslations("plugins.marketplaces.attention");
  const syncCopy = useTranslations("plugins.marketplaces.sync");
  return (
    <>
      {marketplaces.map((row) => (
        <MessageCard
          key={row.id}
          variant="error"
          outerPadding={1}
          innerPadding={1}
          title={t("failedTitle", { name: row.name })}
          description={row.last_error ?? undefined}
          rightChildren={
            <Button
              prominence="secondary"
              size="sm"
              icon={SvgRefreshCw}
              disabled={busy.has(row.id)}
              onClick={() => onSync(row)}
            >
              {syncCopy("now")}
            </Button>
          }
        />
      ))}
    </>
  );
}

interface MarketplacesTableProps {
  /** The page's one subscription, so a sync refreshes the skill lists once. */
  list: MarketplacesState;
  onOpen: (marketplace: MarketplaceSummary) => void;
}

export default function MarketplacesTable({
  list,
  onOpen,
}: MarketplacesTableProps) {
  const t = useTranslations("plugins.marketplaces");
  const tableCopy = useTranslations("skills.adminTable");
  const { marketplaces, error, isLoading, refresh } = list;
  const { busy, syncNow, menu, modals } = useMarketplaceActions({
    refresh: async () => {
      await refresh();
    },
  });

  // The source repeats the name for a marketplace named after its repository.
  const sourceLine = (row: MarketplaceSummary) => {
    const source = marketplaceSource(row);
    return source === row.name ? undefined : source;
  };
  const actionsColumn: TableColumn<MarketplaceSummary> = {
    kind: "actions",
    showColumnVisibility: false,
    showSorting: false,
    cell: (row) =>
      row.can_manage ? (
        <Dropdown align="end" width={60}>
          <Dropdown.Trigger asChild>
            <Button
              prominence="tertiary"
              size="sm"
              icon={SvgMoreHorizontal}
              aria-label={t("menu", { name: row.name })}
              tooltip={t("menu", { name: row.name })}
            />
          </Dropdown.Trigger>
          <Dropdown.Data
            label={t("menu", { name: row.name })}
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
        </Dropdown>
      ) : null,
  };
  const columns: TableColumn<MarketplaceSummary>[] = [
    {
      kind: "data",
      field: "name",
      title: t("columns.marketplace"),
      weight: 50,
      cell: (_name, row) => {
        // Attention lists only the failed rows that the user can manage.
        const failure =
          !row.can_manage && marketplaceSyncState(row) === "failed"
            ? row.last_error
            : null;
        return (
          <AdminNameCell
            icon={SvgGitHub}
            title={row.name}
            description={failure ?? sourceLine(row)}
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
    actionsColumn,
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
  const search = query.trim().toLocaleLowerCase();
  const shownRows = rows.filter((row) =>
    `${row.name} ${marketplaceSource(row)}`.toLocaleLowerCase().includes(search)
  );
  const attention = rows.filter(
    (row) => row.can_manage && marketplaceSyncState(row) === "failed"
  );
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Attention marketplaces={attention} busy={busy} onSync={syncNow} />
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
        getRowLabel={(row) => t("open", { name: row.name })}
      />
      {modals}
    </Section>
  );
}
