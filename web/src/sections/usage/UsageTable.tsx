"use client";

import { useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { InputTypeIn, Table, Text, type TableColumn } from "@opal/components";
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

interface UsageTableProps {
  /** Undefined while the usage loads. */
  rows: UsageTableRow[] | undefined;
  nameHeader: string;
  icon: (row: UsageTableRow) => IconFunctionComponent;
  /** The icon is an avatar, drawn larger. */
  avatar?: boolean;
  onRowClick?: (row: UsageTableRow) => void;
  getRowLabel?: (row: UsageTableRow) => string;
}

/** The spend table of a section of the Usage tab: one row per user or per category. It renders nothing when the period has no usage. */
export default function UsageTable({
  rows,
  nameHeader,
  icon,
  avatar,
  onRowClick,
  getRowLabel,
}: UsageTableProps) {
  const t = useTranslations("admin.usage");
  const locale = useLocale();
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
      { kind: "qualifier", content: "icon", icon, avatar },
      {
        kind: "data",
        field: "name",
        title: nameHeader,
        weight: 38,
        truncate: true,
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
              maxLines={1}
              overflowTooltip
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
  }, [t, locale, nameHeader, icon, avatar, clickable]);

  if (!rows) return <BlockLoader />;

  // A period with no usage shows the figures above and no table.
  if (rows.length === 0) return null;

  return (
    <Table
      items={rows}
      columns={columns}
      getRowId={(row) => row.id}
      pageSize={10}
      initialSorting={[{ id: "cost_cents", desc: true }]}
      onRowClick={onRowClick}
      getRowLabel={getRowLabel}
    />
  );
}
