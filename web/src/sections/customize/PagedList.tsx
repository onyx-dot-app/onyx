"use client";

import { useState, type ReactNode } from "react";
import { Pagination } from "@opal/components";
import { LIST_PAGE_SIZE } from "@/lib/customize/catalog";

interface PagedListProps<TItem> {
  items: readonly TItem[];
  /** @default LIST_PAGE_SIZE */
  pageSize?: number;
  /** A new value goes back to the first page, as a new search does. */
  resetKey?: string;
  /** Renders the items of the shown page. */
  children: (items: readonly TItem[]) => ReactNode;
}

/** A list cut into pages, with the page controls after it once it has more
 * than one page. The caller's container sets the gap between the two. */
export default function PagedList<TItem>({
  items,
  pageSize = LIST_PAGE_SIZE,
  resetKey,
  children,
}: PagedListProps<TItem>) {
  const [shown, setShown] = useState({ page: 1, resetKey });
  // A new key drops the saved page, so the key's old value does not bring
  // that page back.
  if (shown.resetKey !== resetKey) setShown({ page: 1, resetKey });
  const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
  // The list can shrink under the shown page, as a search narrows it.
  const currentPage =
    shown.resetKey === resetKey ? Math.min(shown.page, totalPages) : 1;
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
          onChange={(page) => setShown({ page, resetKey })}
        />
      )}
    </>
  );
}
