"use client";

import { useCallback, useEffect } from "react";
import useSWR, { mutate } from "swr";
import useSWRInfinite from "swr/infinite";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  LibraryFileDetail,
  LibraryFolderContents,
  LibraryRoot,
  LibraryFilePage,
  LibrarySort,
  LibraryTrash,
} from "@/lib/library/types";

/** My Library, the root folder; its id opens its contents. */
export function useLibraryRoot() {
  return useSWR<LibraryRoot, Error>(SWR_KEYS.libraryRoot, errorHandlingFetcher);
}

// The paged hooks' own revalidations: a filtered global mutate skips the
// keys of useSWRInfinite.
const pagedRevalidators = new Set<() => Promise<void>>();

function usePagedRevalidation(revalidate: () => Promise<void>) {
  useEffect(() => {
    pagedRevalidators.add(revalidate);
    return () => {
      pagedRevalidators.delete(revalidate);
    };
  }, [revalidate]);
}

interface Page {
  next_cursor: string | null;
}

/** The loaded pages of a paged library listing, joined. */
function usePages<T extends Page>(
  key: (cursor: string | null) => string | null,
  { keepPreviousData = false }: { keepPreviousData?: boolean } = {}
) {
  const pages = useSWRInfinite<T, Error>(
    (index, previous: T | null) =>
      index === 0
        ? key(null)
        : previous?.next_cursor
          ? key(previous.next_cursor)
          : null,
    errorHandlingFetcher,
    { revalidateAll: true, keepPreviousData }
  );
  const { mutate: refetch, setSize, size } = pages;
  const revalidate = useCallback(async () => {
    await refetch();
  }, [refetch]);
  usePagedRevalidation(revalidate);
  const last = pages.data?.[pages.data.length - 1];
  return {
    pages: pages.data,
    error: pages.error,
    hasMore: !!last?.next_cursor,
    loadingMore: pages.isValidating && pages.size > (pages.data?.length ?? 0),
    loadMore: () => {
      void setSize(size + 1);
    },
  };
}

/** A folder's breadcrumb, child folders and files, a page at a time:
 * folders first. Null waits. */
export function useLibraryFolder(folderId: string | null, sort: LibrarySort) {
  const { pages, ...rest } = usePages<LibraryFolderContents>((cursor) =>
    folderId ? SWR_KEYS.libraryFolder(folderId, sort, cursor) : null
  );
  const first = pages?.[0];
  return {
    ...rest,
    data: first && {
      folder: first.folder,
      breadcrumb: first.breadcrumb,
      folders: pages.flatMap((page) => page.folders),
      files: pages.flatMap((page) => page.files),
    },
    // The last page has files only once every folder is loaded.
    moreFolders:
      rest.hasMore && (pages?.[pages.length - 1]?.files.length ?? 0) === 0,
  };
}

/** Files across the whole library that match `query`, a page at a time.
 * Null waits. */
export function useLibrarySearch(query: string | null, sort: LibrarySort) {
  const { pages, ...rest } = usePages<LibraryFilePage>(
    (cursor) => (query ? SWR_KEYS.libraryRecent(query, sort, cursor) : null),
    { keepPreviousData: true }
  );
  return { ...rest, data: pages && pages.flatMap((page) => page.items) };
}

export function useLibraryFile(fileId: string | null) {
  return useSWR<LibraryFileDetail, Error>(
    fileId ? SWR_KEYS.libraryFile(fileId) : null,
    errorHandlingFetcher
  );
}

/** The Trash, a page at a time: folders first. */
export function useLibraryTrash() {
  const { pages, ...rest } = usePages<LibraryTrash>((cursor) =>
    SWR_KEYS.libraryTrash(cursor)
  );
  return {
    ...rest,
    data: pages && {
      folders: pages.flatMap((page) => page.folders),
      files: pages.flatMap((page) => page.files),
    },
  };
}

/** Refetch every library view after a change: a move or a trash touches
 * more than one folder. */
export async function revalidateLibrary(): Promise<void> {
  await Promise.all([
    mutate((key) => typeof key === "string" && key.startsWith("/api/library/")),
    ...[...pagedRevalidators].map((revalidate) => revalidate()),
  ]);
}
