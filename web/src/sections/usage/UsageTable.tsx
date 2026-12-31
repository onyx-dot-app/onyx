"use client";

import { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  InputTypeIn,
  MessageCard,
  Table,
  Text,
  type TableColumn,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { BlockLoader } from "@opal/loaders";
import type { IconFunctionComponent } from "@opal/types";
import { formatCost, formatTokens } from "@/lib/utils";

export interface UsageTableRow {
  id: string;
  name: string;
  cost_cents: number;
  total_tokens: number;
  input_tokens: number;
  output_tokens: number;
}

interface UsageTableSearch {
  placeholder: string;
  ariaLabel: string;
  /** Shown in the table when the search matches no row. */
  noResults: string;
}

interface UsageTableEmpty {
  title: string;
  description: string;
}

interface UsageTableProps {
  /** Undefined while the usage loads. */
  rows: UsageTableRow[] | undefined;
  nameHeader: string;
  icon: (row: UsageTableRow) => IconFunctionComponent;
  /** Shown in place of the table when the period has no usage. */
  empty: UsageTableEmpty;
  /** A search of the names, for a list that can be long. */
  search?: UsageTableSearch;
  onRowClick?: (row: UsageTableRow) => void;
  getRowLabel?: (row: UsageTableRow) => string;
}

/** The spend table of a section of the Usage tab: one row per user or per category. */
export default function UsageTable({
  rows,
  nameHeader,
  icon,
  empty,
  search,
  onRowClick,
  getRowLabel,
}: UsageTableProps) {
  const t = useTranslations("admin.usage");
  const locale = useLocale();
  const [searchTerm, setSearchTerm] = useState("");
  const clickable = onRowClick !== undefined;

  const columns = useMemo<TableColumn<UsageTableRow>[]>(() => {
    const amount = (
      field: "cost_cents" | "total_tokens" | "input_tokens" | "output_tokens",
      title: string,
      format: (value: number, locale: string) => string,
      primary: boolean
    ): TableColumn<UsageTableRow> => ({
      kind: "data",
      field,
      title,
      weight: primary ? 18 : 13,
      alignment: "right",
      cell: (value) => (
        <span className="tabular-nums">
          <Text
            font={primary ? "main-ui-action" : "main-ui-body"}
            color={primary ? "text-05" : "text-03"}
            wordWrap="whitespace-nowrap"
          >
            {format(value, locale)}
          </Text>
        </span>
      ),
    });
    return [
      { kind: "qualifier", content: "icon", icon },
      {
        kind: "data",
        field: "name",
        title: nameHeader,
        weight: 38,
        cell: (value) => (
          <span
            className={
              clickable
                ? "underline-offset-2 group-hover/row:underline"
                : undefined
            }
          >
            <Text
              font="main-ui-body"
              color="text-05"
              wordWrap="whitespace-nowrap"
            >
              {value}
            </Text>
          </span>
        ),
      },
      amount(
        "cost_cents",
        t("spendByUser.columns.spend.header"),
        formatCost,
        true
      ),
      amount(
        "total_tokens",
        t("spendByUser.columns.tokens.header"),
        formatTokens,
        true
      ),
      amount(
        "input_tokens",
        t("spendByUser.columns.input.header"),
        formatTokens,
        false
      ),
      amount(
        "output_tokens",
        t("spendByUser.columns.output.header"),
        formatTokens,
        false
      ),
    ];
  }, [t, locale, nameHeader, icon, clickable]);

  // Filtered here: the Table's own filter matches each column, so a number would match the token counts too.
  const visibleRows = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    if (!rows || !query) return rows ?? [];
    return rows.filter((row) => row.name.toLowerCase().includes(query));
  }, [rows, searchTerm]);

  if (!rows) return <BlockLoader />;

  if (rows.length === 0) {
    return (
      <MessageCard
        variant="info"
        title={empty.title}
        description={empty.description}
      />
    );
  }

  return (
    <Section alignItems="stretch" gap={2} height="fit">
      {search && (
        <div className="sm:max-w-72">
          <InputTypeIn
            value={searchTerm}
            placeholder={search.placeholder}
            aria-label={search.ariaLabel}
            onChange={(event) => setSearchTerm(event.target.value)}
          />
        </div>
      )}
      <Table
        // A new search starts at the first page: fewer rows can leave the old page index past the last page.
        key={searchTerm}
        items={visibleRows}
        columns={columns}
        getRowId={(row) => row.id}
        pageSize={10}
        initialSorting={[{ id: "cost_cents", desc: true }]}
        onRowClick={onRowClick}
        getRowLabel={getRowLabel}
        emptyState={
          <Text font="main-ui-body" color="text-03">
            {search?.noResults}
          </Text>
        }
      />
    </Section>
  );
}
