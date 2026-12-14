"use client";

import { Children, isValidElement, type ReactNode, type Ref } from "react";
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
  /** At the end of the bar, before the actions, such as the count of the
   * selected rows. */
  summary?: ReactNode;
  /** After the search field, each in its own box in the same row, such as
   * selects. Pass several filters as an array. */
  filters?: ReactNode;
  /** At the end of the bar, such as the actions of a selection. */
  actions?: ReactNode;
};

/**
 * A `Table` with its own header bar, set off by a divider: a quiet search
 * field at the start; the filters in a row after it; the summary and the
 * actions at the end; then the table and its footer. The summary and the
 * actions take the free space at the end, so the search and the filters do
 * not move when they show. The caller filters `items` by `search.value` (or
 * passes `query` to filter data columns).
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
        {/* On a narrow bar the filters and the end wrap below the search. */}
        <Section alignItems="stretch" width="auto" height="auto" basis={18}>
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
        {Children.toArray(filters).map((filter, index) => (
          <Section
            key={isValidElement(filter) ? (filter.key ?? index) : index}
            width={12}
            height="auto"
            shrink={false}
          >
            {filter}
          </Section>
        ))}
        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          width="auto"
          height="auto"
          gap={1}
          grow={1}
        >
          {summary}
          {actions}
        </Section>
      </Section>
      <Divider paddingParallel={0} paddingPerpendicular={0} />
      <Table {...tableProps} />
    </Section>
  );
}
