"use client";

import { Children, type ReactNode, type Ref } from "react";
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
  /** The search field at the start of the bar. */
  search?: SearchableTableSearch;
  /** At the end of the bar, before the actions, such as the count of the
   * selected rows. */
  summary?: ReactNode;
  /** After the search field, each in its own box, such as selects. */
  filters?: ReactNode[];
  /** At the end of the bar, such as the actions of a selection. */
  actions?: ReactNode;
};

interface SearchFieldProps {
  search: SearchableTableSearch;
}

function SearchField({ search }: SearchFieldProps) {
  // The compiler treats an object that holds a ref as a ref, so read the
  // search fields one by one.
  const { ref, value, onChange, placeholder, readOnly } = search;
  return (
    <InputTypeIn
      ref={ref}
      icon="search"
      readOnly={readOnly}
      value={value}
      placeholder={placeholder}
      aria-label={placeholder}
      onChange={(event) => onChange(event.target.value)}
      // The rows filter as the user types, so Enter does nothing. In a form,
      // such as an editor, it would otherwise submit the form.
      onKeyDown={(event) => {
        if (event.key === "Enter") event.preventDefault();
      }}
    />
  );
}

/** A `Table` under a `Toolbar` with a search field, the filters, the summary
 * and the actions, set off by a divider. The caller filters `items` by
 * `search.value`, or passes `query`. An empty bar and its divider do not show. */
export function SearchableTable<TData>({
  search,
  summary,
  filters,
  actions,
  ...tableProps
}: SearchableTableProps<TData>) {
  const hasBar =
    search !== undefined ||
    Children.toArray([filters, summary, actions]).length > 0;
  return (
    <Section gap={0} alignItems="stretch" height="auto">
      {hasBar && (
        <>
          <Section alignItems="stretch" height="auto" padding={1}>
            <Toolbar
              search={search && <SearchField search={search} />}
              filters={filters}
              summary={summary}
              actions={actions}
            />
          </Section>
          <Divider paddingParallel={0} paddingPerpendicular={0} />
        </>
      )}
      <Table {...tableProps} />
    </Section>
  );
}
