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
  /** Beside the actions, such as the count of the selected rows. */
  summary?: ReactNode;
  /** After the search field, such as a filter button or select. */
  filters?: ReactNode;
  /** At the end of the bar, such as the actions of a selection. */
  actions?: ReactNode;
};

/**
 * A `Table` with its own header bar, set off by a divider: a quiet search
 * field that fills the bar; then the filters; then a summary beside the
 * actions at the end, so the search does not move when the summary shows;
 * then the table and its footer. The caller filters
 * `items` by `search.value` (or passes `query` to filter data columns).
 */
export function SearchableTable<TData>({
  search,
  summary,
  filters,
  actions,
  ...tableProps
}: SearchableTableProps<TData>) {
  // The compiler treats an object that holds a ref as a ref, so read the
  // search fields one by one.
  const { ref: searchRef, value, onChange, placeholder, readOnly } = search;
  return (
    <Section gap={0} alignItems="stretch" height="auto">
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        height="auto"
        gap={1}
        padding={1}
        wrap
      >
        {/* On a narrow bar the filters and actions wrap below the search. */}
        <Section alignItems="stretch" height="auto" grow={1} basis={12}>
          <InputTypeIn
            ref={searchRef}
            variant="internal"
            icon="search"
            readOnly={readOnly}
            value={value}
            placeholder={placeholder}
            aria-label={placeholder}
            onChange={(event) => onChange(event.target.value)}
          />
        </Section>
        {filters && (
          <Section width={12} height="auto" shrink={false}>
            {filters}
          </Section>
        )}
        {/* The summary stays beside the actions that it describes. */}
        {(summary || actions) && (
          <Section
            flexDirection="row"
            alignItems="center"
            width="auto"
            height="auto"
            gap={0.5}
            shrink={false}
          >
            {summary}
            {actions}
          </Section>
        )}
      </Section>
      <Divider paddingParallel={0} paddingPerpendicular={0} />
      <Table {...tableProps} />
    </Section>
  );
}
