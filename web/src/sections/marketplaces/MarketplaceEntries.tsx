"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Badge,
  InputTypeIn,
  Table,
  Text,
  type TableCellValue,
  type TableColumn,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { SvgBlocks } from "@opal/icons";
import { useMarketplaceCopy } from "@/lib/marketplaces/hooks";
import type {
  MarketplaceDetail,
  MarketplaceEntry,
  SyncedEntryStatus,
} from "@/lib/marketplaces/types";
import { sortMarketplaceEntries } from "@/lib/marketplaces/utils";
import { FilterButton } from "@/sections/customize/CustomizeList";
import { ENTRY_STATUS_COLOR } from "@/sections/marketplaces/MarketplacePreview";

const STATUSES: SyncedEntryStatus[] = ["ok", "blocked", "not_supported"];
const ALL = "all" as const;

interface MarketplaceEntriesProps {
  marketplace: MarketplaceDetail;
  /** Opens the plugin of an entry that became one. */
  onOpenPlugin?: (pluginId: string) => void;
}

/** The entries of the marketplace file in a table that a search and the
 * status pills filter, with why an entry did not become a plugin. */
export default function MarketplaceEntries({
  marketplace,
  onOpenPlugin,
}: MarketplaceEntriesProps) {
  const t = useTranslations("plugins.marketplaces");
  const locale = useLocale();
  const copy = useMarketplaceCopy();
  const [query, setQuery] = useState("");
  const [chosenStatus, setStatus] = useState<SyncedEntryStatus | null>(null);
  const entries = marketplace.entries;
  if (entries.length === 0)
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("detail.noEntries")}
      </Text>
    );

  const detail = (entry: MarketplaceEntry) =>
    copy.entryReason(entry) ?? entry.path ?? "";
  const counts = STATUSES.map((value) => ({
    value,
    count: entries.filter((entry) => entry.status === value).length,
  })).filter(({ count }) => count > 0);
  // A sync can clear the chosen status; the table then shows All.
  const status = counts.some(({ value }) => value === chosenStatus)
    ? chosenStatus
    : null;
  const rows = sortMarketplaceEntries(entries, locale).filter(
    (entry) => status === null || entry.status === status
  );
  const columns: TableColumn<MarketplaceEntry>[] = [
    { kind: "qualifier", content: "icon", icon: () => SvgBlocks },
    {
      kind: "data",
      id: "entry",
      title: t("entries.column"),
      weight: 75,
      // The search matches the name, the path and the reason.
      value: (entry) => `${entry.key} ${entry.path ?? ""} ${detail(entry)}`,
      cell: (_value: TableCellValue, entry: MarketplaceEntry) => (
        <Content
          title={entry.key}
          titleMaxLines={1}
          description={detail(entry) || undefined}
          descriptionMaxLines={2}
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
    <Section gap={2} alignItems="stretch" height="auto">
      <Section flexDirection="row" alignItems="center" height="auto" gap={1}>
        <InputTypeIn
          icon="search"
          value={query}
          placeholder={t("entries.search")}
          aria-label={t("entries.search")}
          onChange={(event) => setQuery(event.target.value)}
        />
        <FilterButton<SyncedEntryStatus | typeof ALL>
          value={status ?? ALL}
          options={[
            {
              value: ALL,
              title: t("entries.filter", {
                label: t("entries.all"),
                count: entries.length,
              }),
            },
            ...counts.map(({ value, count }) => ({
              value,
              title: t("entries.filter", {
                label: t(`status.${value}`),
                count,
              }),
            })),
          ]}
          onChange={(next) => setStatus(next === ALL ? null : next)}
          label={t("entries.filterLabel")}
        />
      </Section>
      <Table
        appearance="list"
        label={t("entries.tableLabel")}
        items={rows}
        columns={columns}
        getRowId={(entry) => entry.key}
        query={query}
        pageSize={25}
        onRowClick={
          onOpenPlugin
            ? (entry) => {
                if (entry.plugin_id) onOpenPlugin(entry.plugin_id);
              }
            : undefined
        }
        canClickRow={(entry) => entry.plugin_id !== null}
        getRowLabel={(entry) => t("open", { name: entry.key })}
        emptyState={
          <Text as="p" font="secondary-body" color="text-03">
            {t("entries.noMatches")}
          </Text>
        }
      />
    </Section>
  );
}
