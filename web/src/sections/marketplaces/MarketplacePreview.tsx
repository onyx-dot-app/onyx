"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Badge,
  Card,
  MessageCard,
  Text,
  type BadgeProps,
  type TableCellValue,
  type TableColumn,
} from "@opal/components";
import { KeyValue, Section } from "@opal/layouts";
import { SvgBlocks } from "@opal/icons";
import type { StatusColor } from "@opal/types";
import type {
  SyncedEntryStatus,
  MarketplacePreview as Preview,
  MarketplacePreviewEntry,
} from "@/lib/marketplaces/types";
import { useMarketplaceCopy } from "@/lib/marketplaces/hooks";
import { sortMarketplaceEntries } from "@/lib/marketplaces/utils";
import AdminTable, {
  AdminNameCell,
  AdminSourceFilter,
} from "@/sections/customize/AdminTable";
import MarketplacePreviewEntryModal, {
  hasPreviewDetails,
} from "@/sections/marketplaces/MarketplacePreviewEntryModal";

export const ENTRY_STATUS_COLOR = {
  ok: "success",
  blocked: "warning",
  not_supported: "default",
} as const satisfies Record<SyncedEntryStatus, StatusColor>;

/** The sync adds the entry: the preview built it, or the sync reads it. */
function isAdded(entry: MarketplacePreviewEntry): boolean {
  return entry.status === "ok" || entry.status === "checked_during_sync";
}

type PreviewFilter = "willInstall" | "withSkippedParts" | "cannotUse";

interface PreviewFilterOption {
  /** Also the key of the option's copy. */
  value: PreviewFilter;
  matches: (entry: MarketplacePreviewEntry) => boolean;
}

const FILTERS: PreviewFilterOption[] = [
  { value: "willInstall", matches: isAdded },
  { value: "withSkippedParts", matches: (entry) => entry.warnings.length > 0 },
  { value: "cannotUse", matches: (entry) => !isAdded(entry) },
];

interface PreviewEntriesProps {
  /** Every entry of the preview, in the order of the rows. */
  entries: MarketplacePreviewEntry[];
}

function PreviewEntries({ entries }: PreviewEntriesProps) {
  const t = useTranslations("plugins.marketplaces");
  const copy = useMarketplaceCopy();
  const [query, setQuery] = useState("");
  const [chosen, setChosen] = useState<PreviewFilter | null>("willInstall");
  const [opened, setOpened] = useState<MarketplacePreviewEntry | null>(null);

  const filters = FILTERS.map((filter) => ({
    ...filter,
    count: entries.filter(filter.matches).length,
  })).filter(({ count }) => count > 0);
  // The table starts on the plugins that the heading counts. With none of
  // them, Will install is not an option and every entry shows.
  const filter = filters.find(({ value }) => value === chosen) ?? null;
  const rows = filter ? entries.filter(filter.matches) : entries;

  const detail = (entry: MarketplacePreviewEntry) =>
    entry.description ?? copy.entryReason(entry) ?? undefined;
  const statusBadge = (entry: MarketplacePreviewEntry): BadgeProps => {
    if (entry.status === "blocked" || entry.status === "not_supported")
      return {
        title: t(`status.${entry.status}`),
        color: ENTRY_STATUS_COLOR[entry.status],
      };
    if (entry.warnings.length > 0)
      return { title: t("preview.withSkippedParts"), color: "warning" };
    // The preview did not build the entry, so it cannot say Will install.
    if (entry.status === "checked_during_sync")
      return { title: t("preview.checkedDuringSync") };
    return { title: t("preview.willInstall"), color: ENTRY_STATUS_COLOR.ok };
  };
  const columns: TableColumn<MarketplacePreviewEntry>[] = [
    {
      kind: "data",
      id: "plugin",
      title: t("preview.pluginColumn"),
      weight: 55,
      // The search matches the name and the line under it.
      value: (entry) => `${entry.key} ${detail(entry) ?? ""}`,
      cell: (_value: TableCellValue, entry: MarketplacePreviewEntry) => (
        <AdminNameCell
          icon={SvgBlocks}
          title={entry.key}
          description={detail(entry)}
          badge={
            entry.version
              ? { title: t("preview.version", { version: entry.version }) }
              : undefined
          }
        />
      ),
    },
    {
      kind: "display",
      id: "installs",
      title: t("preview.installsColumn"),
      width: { weight: 25 },
      cell: (entry) =>
        entry.skills.length + entry.needs.length > 0 && (
          <Text
            as="p"
            font="main-ui-body"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {t("preview.installs", {
              skills: entry.skills.length,
              integrations: entry.needs.length,
            })}
          </Text>
        ),
    },
    {
      kind: "display",
      id: "status",
      title: t("entries.statusColumn"),
      width: { weight: 20 },
      cell: (entry) => <Badge {...statusBadge(entry)} />,
    },
  ];

  return (
    <>
      <AdminTable
        label={t("preview.tableLabel")}
        items={rows}
        columns={columns}
        getRowId={(entry) => entry.key}
        query={query}
        onRowClick={setOpened}
        canClickRow={hasPreviewDetails}
        getRowLabel={(entry) => t("preview.openDetails", { name: entry.key })}
        emptyState={
          <Text as="p" font="secondary-body" color="text-03">
            {t("preview.noMatches")}
          </Text>
        }
        search={{
          value: query,
          onChange: setQuery,
          placeholder: t("preview.search"),
        }}
        filters={[
          <AdminSourceFilter
            key="status"
            label={t("entries.filterLabel")}
            allLabel={t("entries.filter", {
              label: t("entries.all"),
              count: entries.length,
            })}
            value={filter?.value ?? null}
            options={filters.map(({ value, count }) => ({
              value,
              title: t("entries.filter", {
                label: t(`preview.${value}`),
                count,
              }),
            }))}
            onChange={(next) =>
              setChosen(
                FILTERS.find(({ value }) => value === next)?.value ?? null
              )
            }
          />,
        ]}
      />
      {opened && (
        <MarketplacePreviewEntryModal
          entry={opened}
          description={detail(opened)}
          onClose={() => setOpened(null)}
        />
      )}
    </>
  );
}

interface MarketplacePreviewProps {
  preview: Preview;
}

export default function MarketplacePreview({
  preview,
}: MarketplacePreviewProps) {
  const t = useTranslations("plugins.marketplaces");
  const locale = useLocale();
  const entries = sortMarketplaceEntries(preview.entries, locale);
  return (
    <Section gap={3} alignItems="stretch" height="auto">
      <Card padding={4} border="solid">
        <Section gap={3} alignItems="stretch" height="auto">
          <KeyValue
            label={t("source.repository")}
            value={preview.repository}
            mono
          />
          <KeyValue
            label={t("source.folder")}
            value={preview.folder ?? t("source.root")}
            mono={preview.folder !== null}
          />
          <KeyValue
            label={t("source.ref")}
            value={preview.ref ?? t("source.defaultBranch")}
            mono={preview.ref !== null}
          />
          {preview.revision && (
            <KeyValue
              label={t("source.commit")}
              value={preview.revision.slice(0, 12)}
              mono
            />
          )}
        </Section>
      </Card>
      {preview.status === "failed" ? (
        <MessageCard
          variant="error"
          outerPadding={1}
          innerPadding={1}
          title={t("preview.failedTitle")}
          description={preview.reason ?? undefined}
        />
      ) : (
        <Section gap={2} alignItems="stretch" height="auto">
          <Text as="p" font="main-ui-action" color="text-04">
            {t("preview.title", {
              name: preview.name ?? preview.repository,
              count: entries.filter(isAdded).length,
            })}
          </Text>
          {entries.length === 0 ? (
            <Text as="p" font="secondary-body" color="text-03">
              {t("preview.empty")}
            </Text>
          ) : (
            <PreviewEntries entries={entries} />
          )}
        </Section>
      )}
    </Section>
  );
}
