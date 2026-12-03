"use client";

import type { ReactNode, Ref } from "react";
import InputTypeIn from "@opal/components/inputs/texts/input-type-in/components";
import { Table } from "@opal/components/table/components";
import { Divider } from "@opal/components/divider/components";
import type { DataTableProps } from "@opal/components/table/components";
import { Section } from "@opal/layouts";

export interface SearchableTableSearch {
  value: string;
  onChange: (value: string) => void;
  /** Also the search field's accessible name. */
  placeholder: string;
  ref?: Ref<HTMLInputElement>;
  /** Locks the search, as while a bulk action runs. */
  readOnly?: boolean;
}

export type SearchableTableProps<TData> = DataTableProps<TData> & {
  search: SearchableTableSearch;
  /** At the top left of the bar, such as the count of the selected rows. */
  summary?: ReactNode;
  /** After the search field, such as a filter button or select. */
  filters?: ReactNode;
  /** At the right end of the bar, after the search, such as the actions of
   * a selection. */
  actions?: ReactNode;
};

/**
 * A `Table` with its own header bar, set off by a divider: a summary at the
 * start; a quiet search field, the filters and the actions at the end; then
 * the table and its footer. The caller filters
 * `items` by `search.value` (or passes `query` to filter data columns).
 */
export function SearchableTable<TData>({
  search,
  summary,
  filters,
  actions,
  ...tableProps
}: SearchableTableProps<TData>) {
  return (
    <Section gap={0} alignItems="stretch" height="auto">
      {/* The bar is the table's own header: the summary at the start;
            a quiet search, the filters and the actions at the end. */}
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
        gap={1}
        padding={1}
      >
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          width="auto"
          height="auto"
          padding={1}
        >
          {summary}
        </Section>
        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          width="auto"
          height="auto"
          gap={1}
        >
          <Section width={20} height="auto">
            <InputTypeIn
              ref={search.ref}
              variant="internal"
              icon="search"
              readOnly={search.readOnly}
              value={search.value}
              placeholder={search.placeholder}
              aria-label={search.placeholder}
              onChange={(event) => search.onChange(event.target.value)}
            />
          </Section>
          {filters && (
            <Section width={12} height="auto">
              {filters}
            </Section>
          )}
          {actions}
        </Section>
      </Section>
      <Divider paddingParallel={0} paddingPerpendicular={0} />
      <Table {...tableProps} />
    </Section>
  );
}
