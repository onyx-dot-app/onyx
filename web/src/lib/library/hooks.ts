"use client";

import { useCallback, useEffect, useMemo } from "react";
import useSWR, { mutate } from "swr";
import useSWRInfinite from "swr/infinite";
import { useTranslations } from "next-intl";
import type {
  LibraryFileDetail,
  LibraryFilePage,
  LibraryFileSnapshot,
  LibraryFolderContents,
  LibraryRootResponse,
} from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { LibraryFileFilters, LibrarySort } from "@/lib/library/utils";

/** The files that the chat's `@` menu offers: the files that the chat
 * `chatId` wrote, then the others whose name holds `query`, then the
 * newest. None until `enabled`, so a composer fetches nothing until the
 * user types `@`. */
export function useMentionableLibraryFiles(
  enabled: boolean,
  query: string,
  chatId: string | null
): LibraryFileSnapshot[] {
  const chat = useSWR<LibraryFilePage, Error>(
    enabled && chatId
      ? SWR_KEYS.libraryRecent(query, { chatId }, "recent", null)
      : null,
    errorHandlingFetcher,
    { keepPreviousData: true }
  );
  const newest = useSWR<LibraryFilePage, Error>(
    enabled ? SWR_KEYS.libraryRecent("", {}, "recent", null) : null,
    errorHandlingFetcher
  );
  const found = useSWR<LibraryFilePage, Error>(
    enabled && query ? SWR_KEYS.libraryRecent(query, {}, "recent", null) : null,
    errorHandlingFetcher,
    { keepPreviousData: true }
  );
  return useMemo(() => {
    const files = new Map<string, LibraryFileSnapshot>();
    for (const file of [
      ...(chatId ? (chat.data?.items ?? []) : []),
      ...(query ? (found.data?.items ?? []) : []),
      ...(newest.data?.items ?? []),
    ])
      if (!files.has(file.id)) files.set(file.id, file);
    return [...files.values()];
  }, [chatId, query, chat.data, found.data, newest.data]);
}

export function useLibraryRoot() {
  return useSWR<LibraryRootResponse, Error>(
    SWR_KEYS.libraryRoot,
    errorHandlingFetcher
  );
}

// A filtered global mutate skips the keys of useSWRInfinite, so each paged
// hook registers its own revalidation.
const pagedRevalidators = new Set<() => Promise<void>>();

/** The loaded pages of a paged library listing. */
function usePages<T extends { next_cursor: string | null }>(
  key: (cursor: string | null) => string | null,
  keepPreviousData = false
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
  useEffect(() => {
    const revalidate = async () => {
      await refetch();
    };
    pagedRevalidators.add(revalidate);
    return () => {
      pagedRevalidators.delete(revalidate);
    };
  }, [refetch]);
  return {
    pages: pages.data,
    error: pages.error,
    hasMore: !!pages.data?.at(-1)?.next_cursor,
    loadingMore: pages.isValidating && size > (pages.data?.length ?? 0),
    loadMore: () => void setSize(size + 1),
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
    moreFolders: rest.hasMore && pages?.at(-1)?.files.length === 0,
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
    true
  );
  return { ...rest, data: pages?.flatMap((page) => page.items) };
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

/** Runs a Library change with a toast for its outcome, then refetches the
 * Library except `keep` (a deleted file's details would 404). True when it
 * succeeded. */
export function useLibraryRun() {
  const t = useTranslations("library");
  return useCallback(
    async (
      work: () => Promise<void>,
      success: string,
      keep?: string
    ): Promise<boolean> => {
      try {
        await work();
        toast.success(success);
        return true;
      } catch (error) {
        toast.error(
          t("toasts.error", {
            detail: error instanceof Error ? error.message : "",
          })
        );
        return false;
      } finally {
        await revalidateLibrary(keep);
      }
    },
    [t]
  );
}
