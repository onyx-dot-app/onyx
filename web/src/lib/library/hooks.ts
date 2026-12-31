"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { LibraryFileMention } from "@onyx-ai/shared/api";
import { useTranslations } from "next-intl";
import useSWR, { type KeyedMutator, useSWRConfig } from "swr";
import { toast } from "@opal/layouts";
import { useDebouncedValue, useHeldValue } from "@opal/hooks";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import {
  errorHandlingFetcher,
  fetchErrorDetail,
  skipRetryOnAuthError,
} from "@/lib/fetcher";
import {
  createLibraryDrives,
  recordLibraryView,
  restoreVersion,
  revalidateLibrary,
} from "@/lib/library/api";
import {
  isLibraryItemGone,
  isStaleVersionError,
  LIBRARY_SEARCH_DEBOUNCE_MS,
  LIBRARY_SUBFOLDERS_MAX,
} from "@/lib/library/constants";
import { useLibraryVersionMaker } from "@/lib/library/labelHooks";
import {
  folderTrail,
  LIBRARY_VERSIONS_TAB,
  libraryFileHref,
  libraryFolderHref,
  type LibraryView,
  libraryViewOf,
  parseLibraryItemPath,
} from "@/lib/library/paths";
import type {
  LibraryChild,
  LibraryChildrenQuery,
  LibraryFeedEntryView,
  LibraryFileView,
  LibraryFolderView,
  LibraryOwner,
  LibraryPageQuery,
  LibraryVersionView,
  PaginatedReturnLibraryChild,
} from "@/lib/library/types";
import type { PickerSections } from "@/lib/skills/picker";
import { librarySearchTerms } from "@/lib/library/searchTerms";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useOpenFileInPanel } from "@/lib/chat/filesPanel";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { subscribeNewSessionNavigation } from "@/lib/navigation/hooks";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";

interface LibraryQueryResult<T> {
  data: T | undefined;
  isLoading: boolean;
  /** True while any read runs, also a background revalidation of cached data. */
  isValidating: boolean;
  error: Error | undefined;
  refresh: KeyedMutator<T>;
}

interface LibraryQueryOptions<T> {
  /**
   * Keeps the previous page on screen while another page or sort of the
   * same `group` loads. A key of another group shows no data until its own
   * arrives.
   */
  paged?: boolean;
  /** The list that a paged key reads, such as a folder or a search term. */
  group?: string;
  /** @default true */
  retry?: boolean;
  /** @default true */
  revalidateOnFocus?: boolean;
  fetcher?: (url: string) => Promise<T>;
}

// A file or folder that is gone stays gone: retrying only repeats the 404.
const retryUnlessGone: typeof skipRetryOnAuthError = (error, ...rest) => {
  if (isLibraryItemGone(error)) return;
  skipRetryOnAuthError(error, ...rest);
};

interface HeldPage<T> {
  group: string | undefined;
  data: T;
}

/** Reads a Library route; a null key skips the request. */
function useLibraryQuery<T>(
  key: string | null,
  {
    paged = false,
    group,
    retry = true,
    revalidateOnFocus = true,
    fetcher = errorHandlingFetcher,
  }: LibraryQueryOptions<T> = {}
): LibraryQueryResult<T> {
  const {
    data: own,
    error,
    isLoading,
    isValidating,
    mutate,
  } = useSWR<T, Error>(key, fetcher, {
    onErrorRetry: retryUnlessGone,
    shouldRetryOnError: retry,
    revalidateOnFocus,
  });
  const [held, setHeld] = useState<HeldPage<T> | null>(null);
  if (
    paged &&
    own !== undefined &&
    (held === null || held.data !== own || held.group !== group)
  )
    setHeld({ group, data: own });
  // After a failure the held rows would pass for the ones that did not load.
  const keepsHeld =
    paged && key !== null && error === undefined && held?.group === group;
  const data = own ?? (keepsHeld && held ? held.data : undefined);
  // A key with no data and no error yet is loading, so a list never reads
  // as empty before its first page.
  const loading =
    isLoading || (key !== null && data === undefined && error === undefined);
  return {
    data,
    error,
    isLoading: loading,
    isValidating,
    refresh: mutate,
  };
}

/** The drives; a user with no My files yet gets it made here. */
async function fetchLibraryDrives(url: string): Promise<LibraryFolderView[]> {
  const drives = await errorHandlingFetcher<LibraryFolderView[]>(url);
  return drives.length > 0 ? drives : createLibraryDrives();
}

/** The viewer's My files root; `enabled: false` skips the request. */
export function useLibraryDrives(enabled = true) {
  const { data, error, isLoading, refresh } = useLibraryQuery(
    enabled ? SWR_KEYS.libraryDrives : null,
    { fetcher: fetchLibraryDrives }
  );
  return { root: data?.[0], error, isLoading, refresh };
}

export function useLibraryFolder(folderId: string | null) {
  return useLibraryQuery<LibraryFolderView>(
    folderId ? SWR_KEYS.libraryFolder(folderId) : null
  );
}

export function useLibraryChildren(
  folderId: string | null,
  query: LibraryChildrenQuery
) {
  return useLibraryQuery<PaginatedReturnLibraryChild>(
    folderId ? SWR_KEYS.libraryChildren(folderId, query) : null,
    { paged: true, group: folderId ?? undefined }
  );
}

/**
 * The folders in a folder, by name, for the sidebar and the folder tiles.
 * `complete` is false when there are more than one request gives, or when
 * they could not be read.
 */
export function useLibrarySubfolders(folderId: string | null) {
  const query = useLibraryChildren(folderId, {
    page: 0,
    pageSize: LIBRARY_SUBFOLDERS_MAX,
    sort: "name",
    order: "asc",
    kind: "folder",
  });
  const folders = query.data?.items ?? [];
  return {
    folders,
    complete: query.data
      ? query.data.total_items <= folders.length
      : query.error === undefined,
    isLoading: query.isLoading,
  };
}

/** The file. A read records no view: the file page calls `recordLibraryView`. */
export function useLibraryFile(
  fileId: string | null,
  { revalidateOnFocus = true }: { revalidateOnFocus?: boolean } = {}
) {
  return useLibraryQuery<LibraryFileView>(
    fileId ? SWR_KEYS.libraryFile(fileId) : null,
    { revalidateOnFocus }
  );
}

export function useLibraryVersions(fileId: string | null) {
  return useLibraryQuery<LibraryVersionView[]>(
    fileId ? SWR_KEYS.libraryVersions(fileId) : null
  );
}

/** The viewer's recently opened or changed files (Recent); `enabled: false`
 * skips the request. */
export function useLibraryRecent(query: LibraryPageQuery, enabled = true) {
  return useLibraryQuery<PaginatedReturnLibraryChild>(
    enabled ? SWR_KEYS.libraryRecent(query) : null,
    { paged: true }
  );
}

/** Up to three files for the Library home's Suggested row. */
export function useLibrarySuggested(enabled = true) {
  return useLibraryQuery<LibraryChild[]>(
    enabled ? SWR_KEYS.librarySuggested : null
  );
}

/** The files and folders whose name matches `q`; a null or blank `q` skips
 * the request. */
export function useLibrarySearch(
  q: string | null,
  query: LibraryPageQuery,
  sort: "name" | "relevance" = "name"
) {
  const trimmed = q?.trim();
  return useLibraryQuery<PaginatedReturnLibraryChild>(
    trimmed ? SWR_KEYS.librarySearch(trimmed, query, sort) : null,
    { paged: true, group: trimmed }
  );
}

/** The Library view of the open page. */
export function useCurrentLibraryView(): LibraryView | null {
  return libraryViewOf(usePathname());
}

/**
 * The one of `topFolders` that is open or holds the open folder or file: null
 * when none does, undefined while the page's item or `topFolders` (undefined)
 * loads.
 */
export function useCurrentTopFolderId(
  topFolders: LibraryChild[] | undefined
): string | null | undefined {
  const item = parseLibraryItemPath(usePathname());
  const folder = useLibraryFolder(item?.kind === "folder" ? item.id : null);
  const file = useLibraryFile(item?.kind === "file" ? item.id : null, {
    revalidateOnFocus: false,
  });
  const isTop = (id?: string) =>
    topFolders?.some((top) => top.id === id) ?? false;
  // Known from the URL, so a click on a folder selects it at once.
  if (item?.kind === "folder" && isTop(item.id)) return item.id;
  if (item === null) return null;
  if (!topFolders || folder.isLoading || file.isLoading) return undefined;
  const trail = folder.data ? folderTrail(folder.data) : file.data?.breadcrumb;
  // The first crumb is My files.
  const top = trail?.[1]?.id;
  return top !== undefined && isTop(top) ? top : null;
}

/** The text of a page's name search, and the term it searches for. */
export function useLibraryNameSearch() {
  const [query, setQuery] = useState("");
  const debounced = useDebouncedValue(query, LIBRARY_SEARCH_DEBOUNCE_MS);
  // Clearing the field returns at once; typing waits for the debounce.
  const term = query.trim() ? debounced.trim() : "";
  return { query, setQuery, term, searching: term !== "" };
}

/**
 * Gives the record of a Library file that this page already read, as a chat
 * file card reads it (`useChatArtifact`), with no request: undefined for a
 * file that the page did not read, that failed or that is not in the
 * viewer's Library.
 */
function useCachedLibraryFile(): (
  fileId: string
) => LibraryFileView | undefined {
  const { cache } = useSWRConfig();
  return useCallback(
    (fileId: string) => {
      const entry = cache.get(SWR_KEYS.chatArtifact(fileId, null));
      const file: ChatArtifactFile | undefined = entry?.data;
      return (file && !entry?.error && file.library) || undefined;
    },
    [cache]
  );
}

/** A Library file, at `version` when one is given, or a Library folder. */
export type LibraryItemTarget =
  | { fileId: string; version?: number | null }
  | { folderId: string };

interface OpenLibraryItemOptions {
  /** Where there is no panel, the page opens in a new tab, so an unsent
   * message stays. Else the app goes to the page. */
  newTab?: boolean;
  /** Opens a file only in the panel, or on its page when this page read
   * the file; false, and nothing done, for another file. */
  knownOnly?: boolean;
  /** Runs just before the item opens, such as to close a modal. */
  beforeOpen?: () => void;
}

/**
 * Opens a Library item from a chat. A file opens in the chat's panel, else
 * on its Library page; a folder opens on its page. True when it opens.
 */
export function useOpenLibraryItem(): (
  target: LibraryItemTarget,
  options?: OpenLibraryItemOptions
) => boolean {
  const navigation = useNavigation();
  const openInPanel = useOpenFileInPanel();
  const cachedLibraryFile = useCachedLibraryFile();
  return useCallback(
    (target, { newTab = false, knownOnly = false, beforeOpen } = {}) => {
      let href: `/app/library/${string}`;
      if ("folderId" in target) {
        href = libraryFolderHref(target.folderId);
      } else {
        const { fileId, version = null } = target;
        if (openInPanel(fileId, version, beforeOpen)) return true;
        if (knownOnly && !cachedLibraryFile(fileId)) return false;
        href = libraryFileHref(fileId, version);
      }
      if (newTab) {
        window.open(href, "_blank");
        return true;
      }
      beforeOpen?.();
      navigation.go(href);
      return true;
    },
    [navigation, openInPanel, cachedLibraryFile]
  );
}

const prefetchedFilePages = new Set<string>();

/**
 * Prefetches the page of a Library file, once for each file in the app's
 * life. A chat calls it when the person points at a card, not for each card
 * that renders, so a chat with many files makes few requests.
 */
export function usePrefetchLibraryFilePage(): (fileId: string) => void {
  const navigation = useNavigation();
  return useCallback(
    (fileId: string) => {
      if (prefetchedFilePages.has(fileId)) return;
      prefetchedFilePages.add(fileId);
      navigation.prefetch(libraryFileHref(fileId));
    },
    [navigation]
  );
}

/**
 * The Library file that a new-session link opens (Ask Onyx), as a mention
 * to attach under the empty prompt. `openFile` wraps the panel's opener for
 * `useOpenArtifactFromUrl`. The mention goes when the page leaves the new
 * session or goes to a different one.
 */
export function useNewSessionLibraryFile(
  onNewSession: boolean,
  fromLink: boolean,
  openPanelFile: (file: PublishedFile, pinVersion: boolean) => void
): {
  mention: LibraryFileMention | null;
  /** The link's file opened or failed to load. The composer stays the
   * link's, so the text typed meanwhile stays too. */
  linkDone: boolean;
  openFile: (file: ChatArtifactFile, pinVersion: boolean) => void;
  onFailed: () => void;
} {
  const [mention, setMention] = useState<LibraryFileMention | null>(null);
  const [linkDone, setLinkDone] = useState(false);
  if (!onNewSession && mention !== null) setMention(null);
  if (!onNewSession && linkDone) setLinkDone(false);
  useEffect(
    () =>
      subscribeNewSessionNavigation(() => {
        setMention(null);
        setLinkDone(false);
      }),
    []
  );
  const onFailed = useCallback(() => setLinkDone(fromLink), [fromLink]);
  const openFile = useCallback(
    (file: ChatArtifactFile, pinVersion: boolean) => {
      openPanelFile(file, pinVersion);
      setLinkDone(fromLink);
      if (fromLink && file.library)
        setMention({
          type: "library_file",
          artifact_id: file.library.id,
          name: file.library.name,
        });
    },
    [fromLink, openPanelFile]
  );
  return { mention, linkDone, openFile, onFailed };
}

/** The viewer as the Library names a person: the owner of each item. */
export function useLibraryViewer(): LibraryOwner {
  const { user } = useUser();
  return {
    id: user?.id ?? "",
    email: user?.email ?? "",
    name: user?.personalization?.name || null,
  };
}

export interface LibraryVersionRestore {
  busy: boolean;
  isStale: boolean;
  restore: (version: number) => Promise<void>;
  reload: () => Promise<void>;
}

/**
 * Restore of an older version as a new, newest version. `newest` is the
 * newest version the caller knows (`newestKnownVersion`); `requestedVersion`
 * is the `?version` on screen, and after a restore the page opens the
 * newest. `isStale`: the file got a newer version first, until a read of the
 * file or its versions (`reload`) finds it. The file page holds one for all
 * its restore controls, so they agree.
 */
export function useRestoreLibraryVersion(
  fileId: string,
  newest: number,
  requestedVersion: number | null
): LibraryVersionRestore {
  const t = useTranslations("library.file.versions");
  const navigation = useNavigation();
  const [busy, setBusy] = useState(false);
  // The newest version that a refused restore named.
  const [staleNewest, setStaleNewest] = useState<number | null>(null);
  // The version on screen; undefined after the user leaves the page.
  const onScreen = useRef<number | null | undefined>(undefined);
  useEffect(() => {
    onScreen.current = requestedVersion;
    return () => {
      onScreen.current = undefined;
    };
  }, [requestedVersion]);

  async function restore(version: number) {
    if (busy) return;
    setBusy(true);
    try {
      const restored = await restoreVersion(fileId, version, newest);
      toast.success(
        t("restore.successToast", {
          version,
          newVersion: restored.newest_version,
        })
      );
      await revalidateLibrary([fileId]);
      if (requestedVersion !== null && onScreen.current === requestedVersion)
        navigation.go(libraryFileHref(fileId));
    } catch (error) {
      if (isStaleVersionError(error)) setStaleNewest(newest);
      else toast.error(fetchErrorDetail(error) ?? t("restore.failedToast"));
    } finally {
      setBusy(false);
    }
  }

  async function reload() {
    await revalidateLibrary([fileId]);
  }

  return { busy, isStale: staleNewest === newest, restore, reload };
}

/** A tab of the file page's drawer. */
export type LibraryDrawerTab = "details" | "versions";

/**
 * The open drawer tab. A link to `?tab=versions` opens Versions, also on an
 * open page.
 */
export function useLibraryFileDrawer(fileId: string) {
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const tabParam = searchParams?.get("tab") ?? null;
  const [seenTab, setSeenTab] = useState(tabParam);
  const [tab, setTab] = useState<LibraryDrawerTab | null>(
    tabParam === LIBRARY_VERSIONS_TAB ? "versions" : null
  );
  if (tabParam !== seenTab) {
    setSeenTab(tabParam);
    if (tabParam === LIBRARY_VERSIONS_TAB) setTab("versions");
  }
  // Closing drops `?tab=versions`, which the file's tab keeps in its URL:
  // the drawer would open again each time the user comes back.
  const close = useCallback(() => {
    setTab(null);
    if (tabParam === null) return;
    const params = new URLSearchParams(searchParams?.toString());
    params.delete("tab");
    const query = params.toString();
    navigation.go(`${libraryFileHref(fileId)}${query ? `?${query}` : ""}`, {
      replace: true,
      shallow: true,
      scroll: false,
    });
  }, [tabParam, searchParams, navigation, fileId]);
  return { tab, open: setTab, close };
}

/** Records one view per open (Recent): a refresh of the file read records none. */
export function useRecordLibraryView(fileId: string | null) {
  const recordedId = useRef<string | null>(null);
  useEffect(() => {
    if (fileId === null || recordedId.current === fileId) return;
    recordedId.current = fileId;
    recordLibraryView(fileId).catch(() => {
      // Recent is best effort: the page works without the view.
    });
  }, [fileId]);
}

/**
 * Who made the version that arrived, as the notice says it. A version that
 * Onyx saved for no named person names `owner`, as the Versions tab does.
 */
export function useLibraryLiveLine(
  owner: LibraryOwner | undefined
): (entry: LibraryFeedEntryView) => string {
  const t = useTranslations("library.file.live");
  const makerOf = useLibraryVersionMaker(owner);
  return (entry) => {
    const maker = makerOf(entry);
    if (maker.kind === "unknown") return t("unknown");
    if (maker.kind === "onyx")
      return maker.person
        ? t("onyxFor", { name: maker.person.label, who: maker.person.who })
        : t("onyx");
    const { label, who } = maker.person;
    const restored = entry.restored_from_version;
    if (restored !== null)
      return who === "you"
        ? t("ownRestore", { version: restored })
        : t("personRestore", { author: label, version: restored });
    if (who === "you") return t("ownSave");
    return t("person", { author: label });
  };
}

/** The most rows the `@` menu shows. */
const LIBRARY_PICKER_ROWS = 6;
/** The rows a search fetches: more than it shows, so the next letters can
 * narrow them on the client while their own search runs. */
const LIBRARY_PICKER_FETCH = 30;
const LIBRARY_PICKER_DEBOUNCE_MS = 120;

const LIBRARY_PICKER_PAGE: LibraryPageQuery = {
  page: 0,
  pageSize: LIBRARY_PICKER_FETCH,
};

/** The rows of the chat input's `@` menu: the user's recent Library items
 * for a bare `@`, else the files and folders whose name matches the query,
 * best match first. `query` is null while no `@` is at the caret, which
 * fetches nothing, as does a deployment with no Library. The rows of the last request stay while the next one
 * runs, and `filterLibraryPickerEntries` narrows them. */
export function useLibraryPickerEntries(query: string | null): PickerSections {
  const debounced = useDebouncedValue(
    query?.trim() ?? null,
    LIBRARY_PICKER_DEBOUNCE_MS
  );
  const { library_enabled: libraryEnabled } = useSettings();
  // A closed menu fetches nothing at once, not after the delay.
  const trimmed = query === null || !libraryEnabled ? null : debounced;
  const search = useLibrarySearch(trimmed, LIBRARY_PICKER_PAGE, "relevance");
  const recent = useLibraryRecent(LIBRARY_PICKER_PAGE, trimmed === "");
  const fresh =
    trimmed === null ? undefined : trimmed ? search.data : recent.data;
  const data = useHeldValue(fresh, trimmed !== null && fresh === undefined);
  return useMemo(
    () => ({
      skills: [],
      integrations: [],
      library: (data?.items ?? []).map((item) => ({
        kind: "library" as const,
        item,
      })),
    }),
    [data]
  );
}

/** How well a name matches: 0 when it starts with the query, 1 when one of
 * its words starts with the first word, 2 otherwise, as the server ranks. */
function matchRank(name: string, query: string, first: string): number {
  if (name.startsWith(query)) return 0;
  for (
    let at = name.indexOf(first);
    at !== -1;
    at = name.indexOf(first, at + 1)
  ) {
    if (at === 0 || !/[\p{L}\p{N}]/u.test(name[at - 1]!)) return 1;
  }
  return 2;
}

/** The `@` menu's match: the names that hold each word of the query, as the
 * server's search, best match first, at most `LIBRARY_PICKER_ROWS`. */
export function filterLibraryPickerEntries(
  entries: PickerSections,
  query: string
): PickerSections {
  const words = librarySearchTerms(query);
  const [first] = words;
  const whole = query.trim().toLowerCase();
  const ranked = (entries.library ?? [])
    .map((entry, order) => ({
      entry,
      order,
      name: entry.item.name.toLowerCase(),
    }))
    .filter(({ name }) => words.every((word) => name.includes(word)))
    .map((row) => ({
      ...row,
      rank: first === undefined ? 0 : matchRank(row.name, whole, first),
    }))
    .sort((a, b) => a.rank - b.rank || a.order - b.order);
  return {
    skills: [],
    integrations: [],
    library: ranked.slice(0, LIBRARY_PICKER_ROWS).map(({ entry }) => entry),
  };
}
