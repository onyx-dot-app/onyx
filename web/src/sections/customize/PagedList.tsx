"use client";

import { useState, type ReactNode } from "react";
import { Pagination } from "@opal/components";

/** The items that a list of plugins or skills shows on one page. */
export const LIST_PAGE_SIZE = 10;

interface PagedListProps<TItem> {
  items: readonly TItem[];
  /** @default 10 */
  pageSize?: number;
  /** Renders the items of the shown page. */
  children: (items: readonly TItem[]) => ReactNode;
}

/** A list cut into pages, with the page controls after it once it has more
 * than one page. The caller's container sets the gap between the two. */
export default function PagedList<TItem>({
  items,
  pageSize = LIST_PAGE_SIZE,
  children,
}: PagedListProps<TItem>) {
  const [page, setPage] = useState(1);
  const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
  // The list can shrink under the shown page, as a search narrows it.
  const currentPage = Math.min(page, totalPages);
  const start = (currentPage - 1) * pageSize;
  return (
    <>
      {children(items.slice(start, start + pageSize))}
      {totalPages > 1 && (
        <Pagination
          variant="count"
          size="sm"
          currentPage={currentPage}
          totalPages={totalPages}
          pageSize={pageSize}
          totalItems={items.length}
          onChange={setPage}
        />
      )}
    </>
  );
}
