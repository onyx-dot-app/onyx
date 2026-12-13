"use client";

import { useCallback, useEffect, useMemo } from "react";
import useSWR, { mutate } from "swr";
import useSWRInfinite from "swr/infinite";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  LibraryFile,
  LibraryFileDetail,
  LibraryFolderContents,
  LibraryRoot,
  LibraryFilePage,
  LibrarySort,
} from "@/lib/library/types";
import type { LibraryFileFilters } from "@/lib/library/views";

/** The files that the chat's `@` menu offers: the files that the chat
 * `chatId` wrote, then the others whose name holds `query`, then the
 * newest. None until `enabled`, so a composer fetches nothing until the
 * user types `@`. */
export function useMentionableLibraryFiles(
  enabled: boolean,
  query: string,
  chatId: string | null
): LibraryFile[] {
  const chat = useSWR<LibraryFilePage, Error>(
    enabled && chatId
      ? SWR_KEYS.libraryRecent(query, { chatId }, "recent", null)
      : null,
    errorHandlingFetcher,
    { keepPreviousData: true }
  );
  const recent = useSWR<LibraryFilePage, Error>(
    enabled ? SWR_KEYS.libraryRecent("", {}, "recent", null) : null,
    errorHandlingFetcher
  );
  const found = useSWR<LibraryFilePage, Error>(
    enabled && query ? SWR_KEYS.libraryRecent(query, {}, "recent", null) : null,
    errorHandlingFetcher,
    { keepPreviousData: true }
  );
  return useMemo(() => {
    const files = new Map<string, LibraryFile>();
    for (const file of [
      ...(chatId ? (chat.data?.items ?? []) : []),
      ...(query ? (found.data?.items ?? []) : []),
      ...(recent.data?.items ?? []),
    ])
      if (!files.has(file.id)) files.set(file.id, file);
    return [...files.values()];
  }, [chatId, query, chat.data, found.data, recent.data]);
}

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

/** Files across the whole library whose name holds `query`, of `filters`,
 * a page at a time. Neither a query nor filters waits. */
export function useLibraryFiles(
  query: string,
  filters: LibraryFileFilters | null,
  sort: LibrarySort
) {
  const { pages, ...rest } = usePages<LibraryFilePage>(
    (cursor) =>
      query || filters
        ? SWR_KEYS.libraryRecent(query, filters ?? {}, sort, cursor)
        : null,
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

/** Refetch every library view after a change: a move or a delete touches
 * more than one folder. */
export async function revalidateLibrary(except?: string): Promise<void> {
  await Promise.all([
    mutate(
      (key) =>
        typeof key === "string" &&
        key.startsWith("/api/library/") &&
        key !== except
    ),
    ...[...pagedRevalidators].map((revalidate) => revalidate()),
  ]);
}
