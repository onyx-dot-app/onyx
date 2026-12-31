import { FetchError, isNotFoundError } from "@/lib/fetcher";
import { resolveFilePreviewFormat } from "@/lib/filePreview/format";
import type {
  LibraryChild,
  LibraryFileView,
  LibraryOwner,
  LibrarySortState,
  LibraryVersionView,
} from "@/lib/library/types";

export const LIBRARY_PAGE_SIZE = 50;

/** The most folders that one request gives (the server's page limit). */
export const LIBRARY_SUBFOLDERS_MAX = 200;

/** Focuses the Library home's search (`useHotkey` syntax). */
export const LIBRARY_SEARCH_HOTKEY = "mod+p";
export const LIBRARY_SEARCH_DEBOUNCE_MS = 300;

export const DEFAULT_LIBRARY_SORT: LibrarySortState = {
  sort: "name",
  order: "asc",
};

/** Library uploads that run at the same time; each file is one request. */
export const LIBRARY_UPLOAD_CONCURRENCY = 3;

/** Operating-system files that an upload skips. */
const LIBRARY_JUNK_FILE_NAMES: ReadonlySet<string> = new Set([
  ".ds_store",
  "thumbs.db",
]);

export function isLibraryJunkFile(name: string): boolean {
  return LIBRARY_JUNK_FILE_NAMES.has(name.toLowerCase());
}

/** The name people see for an owner or author: the name, else the email. */
export function libraryPersonLabel(person: LibraryOwner): string {
  return person.name?.trim() || person.email;
}

/**
 * A Library file or folder that is not there for this viewer: gone (404),
 * not theirs (403), or no item id (422). A read of it shows "unavailable",
 * and retrying only repeats the answer.
 */
export function isLibraryItemGone(error: unknown): boolean {
  return (
    isNotFoundError(error) ||
    (error instanceof FetchError &&
      (error.status === 403 || error.status === 422))
  );
}

/** A version write (a restore or an upload) refused because the file got a
 * newer version (409). */
export function isStaleVersionError(error: unknown): error is FetchError {
  return (
    error instanceof FetchError &&
    error.status === 409 &&
    typeof error.info?.current_version === "number"
  );
}

/** The file and its newest version, as a stale version write gives them. */
export interface StaleVersion {
  current: LibraryFileView;
  /** The newest version, to name its author. */
  newest: LibraryVersionView | null;
}

/** What a stale version write gives (`isStaleVersionError`), else null. */
export function staleVersionOf(error: unknown): StaleVersion | null {
  if (!isStaleVersionError(error) || !error.info?.current) return null;
  return { current: error.info.current, newest: error.info.newest ?? null };
}

/**
 * The newest version a page knows. The file and versions reads refresh
 * apart, so the newer of the two counts. `versions` is newest first.
 */
export function newestKnownVersion(
  file: Pick<LibraryFileView, "newest_version">,
  versions: LibraryVersionView[] | undefined
): number {
  return Math.max(file.newest_version, versions?.[0]?.version ?? 0);
}

/**
 * A file whose versions the Versions tab compares line by line: Markdown,
 * plain text and code. A CSV previews as a sheet, not as text.
 */
export function isLibraryTextFile(
  file: Pick<LibraryFileView, "name" | "mime_type">
): boolean {
  const kind = resolveFilePreviewFormat(file.name, file.mime_type).kind;
  return kind === "markdown" || kind === "code";
}
