"use client";

import useSWR, { mutate } from "swr";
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

/** A folder's breadcrumb, child folders and files. Null waits. */
export function useLibraryFolder(folderId: string | null) {
  return useSWR<LibraryFolderContents, Error>(
    folderId ? SWR_KEYS.libraryFolder(folderId) : null,
    errorHandlingFetcher
  );
}

/** Files across the whole library that match `query`. Null waits. */
export function useLibrarySearch(query: string | null, sort: LibrarySort) {
  return useSWR<LibraryFilePage, Error>(
    query ? SWR_KEYS.libraryRecent(query, sort) : null,
    errorHandlingFetcher,
    { keepPreviousData: true }
  );
}

export function useLibraryFile(fileId: string) {
  return useSWR<LibraryFileDetail, Error>(
    SWR_KEYS.libraryFile(fileId),
    errorHandlingFetcher
  );
}

export function useLibraryTrash() {
  return useSWR<LibraryTrash, Error>(
    SWR_KEYS.libraryTrash,
    errorHandlingFetcher
  );
}

/** Refetch every library view after a change: a move or a trash touches
 * more than one folder. */
export async function revalidateLibrary(): Promise<void> {
  await mutate(
    (key) => typeof key === "string" && key.startsWith("/api/library/")
  );
}
