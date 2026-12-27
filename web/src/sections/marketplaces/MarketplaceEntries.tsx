"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Badge,
  Text,
  type TableCellValue,
  type TableColumn,
} from "@opal/components";
import { SvgBlocks } from "@opal/icons";
import useUserSkills from "@/hooks/useUserSkills";
import { usePanel } from "@/lib/customize/hooks";
import { useMarketplaceCopy } from "@/lib/marketplaces/hooks";
import { panelShowsSkill } from "@/lib/plugins/directory";
import type {
  MarketplaceDetail,
  MarketplaceEntry,
  SyncedEntryStatus,
} from "@/lib/marketplaces/types";
import { sortMarketplaceEntries } from "@/lib/marketplaces/utils";
import AdminTable, {
  AdminNameCell,
  AdminSourceFilter,
} from "@/sections/customize/AdminTable";
import { ENTRY_STATUS_COLOR } from "@/sections/marketplaces/MarketplacePreview";

const STATUSES: SyncedEntryStatus[] = ["ok", "blocked", "not_supported"];

interface MarketplaceEntriesProps {
  marketplace: MarketplaceDetail;
  /** Opens the plugin of an entry that became one. */
  onOpenPlugin: (pluginId: string) => void;
}

/** The entries of the marketplace file in a table that a search and a status
 * filter narrow, with why an entry did not become a plugin. */
export default function MarketplaceEntries({
  marketplace,
  onOpenPlugin,
}: MarketplaceEntriesProps) {
  const t = useTranslations("plugins.marketplaces");
  const locale = useLocale();
  const copy = useMarketplaceCopy();
  const [query, setQuery] = useState("");
  const [chosenStatus, setStatus] = useState<SyncedEntryStatus | null>(null);
  const panel = usePanel();
  const skills = useUserSkills();
  // The marketplace lists every plugin; the user opens only the ones the
  // plugin list gives them.
  const openable = new Set(
    (skills.data?.customs ?? [])
      .filter((skill) => panelShowsSkill(skill, panel))
      .map((skill) => skill.id)
  );
  const canOpen = (entry: MarketplaceEntry) =>
    entry.plugin_id !== null && openable.has(entry.plugin_id);
  const entries = marketplace.entries;
  if (entries.length === 0)
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("detail.noEntries")}
      </Text>
    );

  const detail = (entry: MarketplaceEntry) =>
    copy.entryReason(entry) ??
    (entry.plugin_id !== null && skills.data && !canOpen(entry)
      ? t("entries.notAvailable")
      : (entry.path ?? ""));
  const statuses = STATUSES.map((value) => ({
    value,
    count: entries.filter((entry) => entry.status === value).length,
  })).filter(({ count }) => count > 0);
  // A sync can clear the chosen status. The table then shows every entry.
  const status = statuses.some(({ value }) => value === chosenStatus)
    ? chosenStatus
    : null;
  const rows = sortMarketplaceEntries(entries, locale).filter(
    (entry) => status === null || entry.status === status
  );
  const columns: TableColumn<MarketplaceEntry>[] = [
    {
      kind: "data",
      id: "entry",
      title: t("entries.column"),
      weight: 75,
      // The search matches the name, the path and the reason.
      value: (entry) => `${entry.key} ${entry.path ?? ""} ${detail(entry)}`,
      cell: (_value: TableCellValue, entry: MarketplaceEntry) => (
        <AdminNameCell
          icon={SvgBlocks}
          title={entry.key}
          description={detail(entry) || undefined}
        />
      ),
    },
    {
      kind: "display",
      id: "status",
      title: t("entries.statusColumn"),
      width: { weight: 25 },
      cell: (entry) => (
        <Badge
          title={t(`status.${entry.status}`)}
          color={ENTRY_STATUS_COLOR[entry.status]}
        />
      ),
    },
  ];

  return (
    <AdminTable
      label={t("entries.tableLabel")}
      items={rows}
      columns={columns}
      getRowId={(entry) => entry.key}
      query={query}
      onRowClick={(entry) => {
        if (entry.plugin_id && canOpen(entry)) onOpenPlugin(entry.plugin_id);
      }}
      canClickRow={canOpen}
      getRowLabel={(entry) => t("open", { name: entry.key })}
      emptyState={
        <Text as="p" font="secondary-body" color="text-03">
          {t("entries.noMatches")}
        </Text>
      }
      search={{
        value: query,
        onChange: setQuery,
        placeholder: t("entries.search"),
      }}
      filters={[
        <AdminSourceFilter
          key="status"
          label={t("entries.filterLabel")}
          allLabel={t("entries.filter", {
            label: t("entries.all"),
            count: entries.length,
          })}
          value={status}
          options={statuses.map(({ value, count }) => ({
            value,
            title: t("entries.filter", {
              label: t(`status.${value}`),
              count,
            }),
          }))}
          onChange={(next) =>
            setStatus(STATUSES.find((value) => value === next) ?? null)
          }
        />,
      ]}
    />
  );
}
