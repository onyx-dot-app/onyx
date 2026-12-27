"use client";

import { Children, isValidElement, type ReactNode } from "react";
import { Section } from "@opal/layouts/general/components";

interface ToolbarProps {
  /** The search field, at the start of the row. */
  search?: ReactNode;
  /** Filter inputs after the search field, each in its own box. */
  filters?: ReactNode[];
  /** At the end of the row, before the actions, such as the count of the
   * selected rows. */
  summary?: ReactNode;
  /** Controls at the end of the row, such as bulk actions. */
  actions?: ReactNode;
}

/** A row of a search field, filters, and a summary with actions above a list
 * or table. The summary and the actions take the free space at the end of
 * the row, so the search field and the filters do not move when they show.
 * On a narrow page the items wrap to new lines. */
function Toolbar({ search, filters = [], summary, actions }: ToolbarProps) {
  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      alignItems="center"
      height="auto"
      gap={2}
      wrap
    >
      {search && (
        <Section height="auto" alignItems="stretch" basis={18}>
          {search}
        </Section>
      )}
      {Children.toArray(filters).map((filter, index) => (
        <Section
          key={isValidElement(filter) ? (filter.key ?? index) : index}
          height="auto"
          alignItems="stretch"
          basis={12}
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
  );
}

export { Toolbar, type ToolbarProps };
