"use client";

import type { ReactNode, Ref } from "react";
import InputTypeIn from "@opal/components/inputs/texts/input-type-in/components";
import { Table } from "@opal/components/table/components";
import { Divider } from "@opal/components/divider/components";
import type { DataTableProps } from "@opal/components/table/components";
import { Section, Toolbar } from "@opal/layouts";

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
  /** After the search field, each in its own box, such as selects. */
  filters?: ReactNode[];
  /** At the end of the bar, such as the actions of a selection. */
  actions?: ReactNode;
};

/**
 * A `Table` with its own header bar, set off by a divider: a `Toolbar` with
 * a search field, the filters, and the summary and the actions at the end;
 * then the table and its footer. The search field has the border of the
 * filter selects, so the bar reads as one row of inputs. The caller filters `items` by
 * `search.value` (or passes `query` to filter data columns).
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
      <Section alignItems="stretch" height="auto" padding={1}>
        <Toolbar
          search={
            <InputTypeIn
              ref={searchRef}
              icon="search"
              readOnly={readOnly}
              value={value}
              placeholder={placeholder}
              aria-label={placeholder}
              onChange={(event) => onChange(event.target.value)}
            />
          }
          filters={filters}
          summary={summary}
          actions={actions}
        />
      </Section>
      <Divider paddingParallel={0} paddingPerpendicular={0} />
      <Table {...tableProps} />
    </Section>
  );
}
