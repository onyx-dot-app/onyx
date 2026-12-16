"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import type { TableCellValue, TableColumn } from "@opal/components";
import AdminTable, {
  AdminNameCell,
  AdminSourceFilter,
} from "@/sections/customize/AdminTable";
import type { IntegrationActionView } from "@/lib/integrations/types";

/** The words of a name or description, so "reset_cache", "Reset cache." and
 * "Reset-Cache" compare as one. */
const words = (text: string) =>
  text
    .replace(/\.$/, "")
    .replace(/[\s_-]+/g, " ")
    .trim()
    .toLowerCase();

// The full description, so a search still finds the words of a hidden one.
const searchText = (row: ActionRow<IntegrationActionView>) =>
  `${row.name} ${row.action.description ?? ""}`;

export interface ActionRow<T extends IntegrationActionView> {
  action: T;
  name: string;
  /** Empty when it only repeats the name. */
  description: string;
}

type ActionType = "read" | "write" | "unknown";

function actionType(action: IntegrationActionView): ActionType {
  if (action.read_only === true) return "read";
  if (action.read_only === false) return "write";
  return "unknown";
}

interface IntegrationActionsTableProps<T extends IntegrationActionView> {
  /** The available actions. */
  actions: T[];
  /** The product of each MCP server, by server id. */
  productNames?: ReadonlyMap<number, string>;
  /** The columns after the action's name. */
  columns: TableColumn<ActionRow<T>>[];
  /** Row selection, for a bulk bar in `headerActions`. A change of the type
   * filter clears it, so it never holds a hidden row. */
  selection?: {
    values: ReadonlySet<string>;
    onChange: (values: ReadonlySet<string>) => void;
  };
  /** At the end of the header bar, from the actions that the type filter
   * and the search show. */
  headerActions?: (shown: T[]) => ReactNode;
}

/** The actions of an integration: a paged table with search and a type
 * filter, one row per action with its name, type badge and description,
 * then the caller's columns. */
export default function IntegrationActionsTable<
  T extends IntegrationActionView,
>({
  actions,
  productNames,
  columns,
  selection,
  headerActions,
}: IntegrationActionsTableProps<T>) {
  const t = useTranslations("admin.integrations.detail.actions");
  const [query, setQuery] = useState("");
  const [type, setType] = useState<string | null>(null);

  // Two products of one app can have actions with the same name; only those
  // names show their product.
  const nameCounts = new Map<string, number>();
  for (const action of actions)
    nameCounts.set(
      action.display_name,
      (nameCounts.get(action.display_name) ?? 0) + 1
    );
  const typed: ActionRow<T>[] = actions
    .filter((action) => type === null || actionType(action) === type)
    .map((action) => {
      const product =
        action.mcp_server_id == null
          ? undefined
          : productNames?.get(action.mcp_server_id);
      return {
        action,
        name:
          product && (nameCounts.get(action.display_name) ?? 0) > 1
            ? `${action.display_name} (${product})`
            : action.display_name,
        description:
          action.description &&
          words(action.description) !== words(action.display_name)
            ? action.description
            : "",
      };
    });
  const term = query.toLowerCase();
  const rows = term
    ? typed.filter((row) => searchText(row).toLowerCase().includes(term))
    : typed;

  const qualifier: TableColumn<ActionRow<T>>[] = selection
    ? [
        {
          kind: "qualifier",
          selectLabel: (row) => t("select", { name: row.name }),
        },
      ]
    : [];

  return (
    <AdminTable
      // A new type filter starts again on page 1.
      key={type ?? "all"}
      label={t("title")}
      items={rows}
      columns={[
        ...qualifier,
        {
          kind: "data",
          id: "action",
          title: t("columns.action"),
          value: searchText,
          weight: 60,
          sortable: false,
          truncate: true,
          cell: (_value: TableCellValue, row: ActionRow<T>) => (
            <AdminNameCell
              title={row.name}
              description={
                row.action.always_asks
                  ? t("alwaysAsks")
                  : row.description || undefined
              }
              badge={
                row.action.read_only === true
                  ? { title: t("badge.readOnly") }
                  : row.action.read_only === false
                    ? { title: t("badge.write") }
                    : undefined
              }
            />
          ),
        },
        ...columns,
      ]}
      getRowId={(row) => String(row.action.id)}
      selectionBehavior={selection ? "multi-select" : "no-select"}
      values={selection?.values}
      onSelectionChange={selection?.onChange}
      // The rows are already searched; the table still reads the search to
      // go back to page 1.
      query={query}
      search={{
        value: query,
        onChange: setQuery,
        placeholder: t("search", { count: typed.length }),
      }}
      filters={[
        <AdminSourceFilter
          key="type"
          label={t("filter.label")}
          allLabel={t("filter.all")}
          value={type}
          options={[
            { value: "read", title: t("badge.readOnly") },
            { value: "write", title: t("badge.write") },
            ...(actions.some((action) => actionType(action) === "unknown")
              ? [{ value: "unknown", title: t("filter.unknown") }]
              : []),
          ]}
          onChange={(next) => {
            setType(next);
            selection?.onChange(new Set());
          }}
        />,
      ]}
      actions={headerActions?.(rows.map((row) => row.action))}
    />
  );
}
