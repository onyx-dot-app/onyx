"use client";

import { useTranslations } from "next-intl";
import {
  InputSingleSelect,
  SearchableTable,
  Text,
  type BadgeProps,
  type SearchableTableProps,
  type SelectOptions,
  type TableColumn,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

/** The table of each list of the Skills, Integrations and Plugins pages: rows
 * resting on the page with dividers, ten to a page. A list with a search has
 * the bar above them, with the selected count at its end. */
export default function AdminTable<TData>(props: SearchableTableProps<TData>) {
  const bulkCopy = useTranslations("skills.bulk");
  const selected = props.values?.size ?? 0;
  return (
    <SearchableTable
      appearance="list"
      pageSize={10}
      // The bar above shows the count, so the footer is only the pages.
      footer={{ selectionSummary: false }}
      summary={
        selected > 0 && (
          <Text font="main-ui-action" color="text-04">
            {bulkCopy("selected", { count: selected })}
          </Text>
        )
      }
      {...props}
    />
  );
}

/** The columns that a phone shows: the select box, the name, which takes
 * the width, and the "…" menu. */
export function phoneColumns<TData>(
  columns: TableColumn<TData>[]
): TableColumn<TData>[] {
  return columns
    .filter(
      (column) =>
        column.kind === "qualifier" ||
        column.kind === "actions" ||
        (column.kind === "data" && "field" in column && column.field === "name")
    )
    .map((column) =>
      column.kind === "data" ? { ...column, weight: 100 } : column
    );
}

interface AdminNameCellProps {
  icon?: IconFunctionComponent;
  title: string | RichStr;
  description?: string | RichStr;
  badge?: BadgeProps | BadgeProps[];
}

/** The name cell of an admin table: the title and description on one line
 * each, and the icon, when given, centred on them, so a logo sits in the
 * middle of the row. */
export function AdminNameCell({
  icon: Icon,
  title,
  description,
  badge,
}: AdminNameCellProps) {
  return (
    <Section flexDirection="row" alignItems="center" gap={0.75} height="auto">
      {Icon && (
        <div className="shrink-0">
          <Icon size={20} />
        </div>
      )}
      {/* No width of its own: a long description cannot widen the table, so
          the one-line clamp cuts it and the row's "…" stays on screen. */}
      <div className="w-0 min-w-0 flex-1">
        <Content
          title={title}
          description={description}
          badge={badge}
          titleMaxLines={1}
          descriptionMaxLines={1}
        />
      </div>
    </Section>
  );
}

interface AdminSourceFilterProps {
  /** The filter's accessible name, such as "Filter by marketplace". */
  label: string;
  /** The option that shows every row, such as "All marketplaces". */
  allLabel: string;
  /** The chosen value, or null for all. */
  value: string | null;
  /** The values the rows can have, in order, loose or under titled groups. */
  options: SelectOptions;
  onChange: (value: string | null) => void;
  disabled?: boolean;
}

/** A single-value filter of an admin table, beside its group filter. */
export function AdminSourceFilter({
  label,
  allLabel,
  value,
  options,
  onChange,
  disabled,
}: AdminSourceFilterProps) {
  return (
    <InputSingleSelect
      aria-label={label}
      placeholder={allLabel}
      // Tall enough for two titled groups without a cut-off last row.
      dropdownMaxHeight="24rem"
      value={value ?? ALL}
      defaultOption={ALL}
      disabled={disabled}
      // It only filters the rows shown, so a read-only page keeps it.
      readingAid
      options={[{ value: ALL, title: allLabel }, ...options]}
      onValueChange={(next) => onChange(next === ALL ? null : next)}
    />
  );
}

const ALL = "all";
