"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Badge,
  Button,
  Dropdown,
  InputTypeIn,
  Table,
  Text,
  type TableCellValue,
  type TableColumn,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { SvgBlocks, SvgFilter } from "@opal/icons";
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
import { ENTRY_STATUS_COLOR } from "@/sections/marketplaces/MarketplacePreview";

const STATUSES: SyncedEntryStatus[] = ["ok", "blocked", "not_supported"];

interface MarketplaceEntriesProps {
  marketplace: MarketplaceDetail;
  /** Opens the plugin of an entry that became one. */
  onOpenPlugin: (pluginId: string) => void;
}

/** The entries of the marketplace file in a table that a search and the
 * status pills filter, with why an entry did not become a plugin. */
interface FilterButtonProps<T extends string> {
  value: T;
  /** The first option shows everything; the button looks pressed on any other. */
  options: { value: T; title: string }[];
  onChange: (value: T) => void;
  label: string;
}

/** An icon button that opens a menu with one choice of filter. */
function FilterButton<T extends string>({
  value,
  options,
  onChange,
  label,
}: FilterButtonProps<T>) {
  return (
    <Dropdown align="end" width={60}>
      <Dropdown.Trigger asChild>
        <Button
          prominence="tertiary"
          icon={SvgFilter}
          interaction={value === options[0]?.value ? "rest" : "hover"}
          aria-label={label}
          tooltip={label}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        label={label}
        items={options.map((option) => ({
          kind: "option" as const,
          value: option.value,
          title: option.title,
        }))}
        value={value}
        onSelect={(selected) => {
          const next = options.find(
            (option) => option.value === selected.value
          );
          if (next) onChange(next.value);
        }}
      />
    </Dropdown>
  );
}

export default function MarketplaceEntries({
  marketplace,
  onOpenPlugin,
}: MarketplaceEntriesProps) {
  const t = useTranslations("plugins.marketplaces");
  const locale = useLocale();
  const copy = useMarketplaceCopy();
  const [query, setQuery] = useState("");
  const [chosenStatus, setStatus] = useState<SyncedEntryStatus | "all">("all");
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
  const filters = [
    { value: "all" as const, label: t("entries.all"), count: entries.length },
    ...STATUSES.map((value) => ({
      value,
      label: t(`status.${value}`),
      count: entries.filter((entry) => entry.status === value).length,
    })).filter(({ count }) => count > 0),
  ];
  // A sync can clear the chosen status; the table then shows All.
  const status = filters.some(({ value }) => value === chosenStatus)
    ? chosenStatus
    : "all";
  const rows = sortMarketplaceEntries(entries, locale).filter(
    (entry) => status === "all" || entry.status === status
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
        <FilterButton<SyncedEntryStatus | "all">
          value={status}
          options={filters.map(({ value, label, count }) => ({
            value,
            title: t("entries.filter", { label, count }),
          }))}
          onChange={setStatus}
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
      />
    </Section>
  );
}
