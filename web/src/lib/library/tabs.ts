import { LIBRARY_PATH } from "@/lib/library/paths";
import {
  closePanelTab,
  openPanelTab,
  type PanelTabsState,
} from "@/lib/outputPanel/tabs";

/** An open file tab: the file, its last URL and the last name seen. */
export interface LibraryFileTab {
  id: string;
  /** Path and query, so a return keeps `?version=` and `?tab=`. */
  url: string;
  name: string | null;
}

/** The open file tabs. The URL tells which one is active. */
export type LibraryTabsState = Pick<
  PanelTabsState<LibraryFileTab>,
  "tabs" | "history"
>;

export const LIBRARY_TABS_MAX = 20;

export const EMPTY_LIBRARY_TABS: LibraryTabsState = { tabs: [], history: [] };

const tabId = (tab: LibraryFileTab) => tab.id;

function sameTabs(a: LibraryTabsState, b: LibraryTabsState): boolean {
  return (
    a.tabs.length === b.tabs.length &&
    a.tabs.every((tab, index) => {
      const other = b.tabs[index];
      return (
        other !== undefined &&
        tab.id === other.id &&
        tab.url === other.url &&
        tab.name === other.name
      );
    }) &&
    a.history.length === b.history.length &&
    a.history.every((id, index) => b.history[index] === id)
  );
}

/**
 * Opens a file's tab, or updates it, and makes it the most recent. A new tab
 * goes right after the active file tab, or last when the Library tab is
 * active. Past the cap, the least recently used other tab closes.
 */
export function openFileTab(
  state: LibraryTabsState,
  file: { id: string; url: string; name?: string | null },
  activeId: string | null
): LibraryTabsState {
  const existing = state.tabs.find((tab) => tab.id === file.id);
  const opened = openPanelTab(
    { ...state, activeId },
    { id: file.id, url: file.url, name: file.name ?? existing?.name ?? null },
    tabId,
    { insertAfterActive: true, maxTabs: LIBRARY_TABS_MAX, replaceOpen: true }
  );
  const next = { tabs: opened.tabs, history: opened.history };
  return sameTabs(state, next) ? state : next;
}

/**
 * Closes a tab. When it was the active one, `next` is the URL to show: the
 * right neighbor, else the left one, else `libraryUrl`.
 */
export function closeFileTab(
  state: LibraryTabsState,
  id: string,
  activeId: string | null,
  libraryUrl: string = LIBRARY_PATH
): { state: LibraryTabsState; next: string | null } {
  if (!state.tabs.some((tab) => tab.id === id)) return { state, next: null };
  const closed = closePanelTab({ ...state, activeId }, id, tabId, {
    toNeighbor: true,
  });
  const next =
    id !== activeId
      ? null
      : (closed.tabs.find((tab) => tab.id === closed.activeId)?.url ??
        libraryUrl);
  return { state: { tabs: closed.tabs, history: closed.history }, next };
}

/** Records the last name seen for a tab, so a reload labels it at once. */
export function nameFileTab(
  state: LibraryTabsState,
  id: string,
  name: string
): LibraryTabsState {
  const tab = state.tabs.find((candidate) => candidate.id === id);
  if (!tab || tab.name === name) return state;
  return {
    ...state,
    tabs: state.tabs.map((candidate) =>
      candidate.id === id ? { ...candidate, name } : candidate
    ),
  };
}

/**
 * Reads stored tabs, dropping anything malformed. A state stored before the
 * history (each tab with a `usedAt` time) gets its history from those times.
 */
export function parseLibraryTabs(raw: string | null): LibraryTabsState {
  if (!raw) return EMPTY_LIBRARY_TABS;
  try {
    const value: unknown = JSON.parse(raw);
    if (typeof value !== "object" || value === null) return EMPTY_LIBRARY_TABS;
    const record: Record<string, unknown> = { ...value };
    const tabs: LibraryFileTab[] = [];
    const usedAt = new Map<string, number>();
    if (Array.isArray(record.tabs)) {
      for (const item of record.tabs) {
        if (typeof item !== "object" || item === null) continue;
        const tab: Record<string, unknown> = { ...item };
        if (
          typeof tab.id !== "string" ||
          typeof tab.url !== "string" ||
          !tab.url.startsWith(`${LIBRARY_PATH}/files/`) ||
          tabs.some((open) => open.id === tab.id)
        )
          continue;
        tabs.push({
          id: tab.id,
          url: tab.url,
          name: typeof tab.name === "string" ? tab.name : null,
        });
        if (typeof tab.usedAt === "number") usedAt.set(tab.id, tab.usedAt);
      }
    }
    const kept = tabs.slice(0, LIBRARY_TABS_MAX);
    const openIds = new Set(kept.map(tabId));
    const stored = Array.isArray(record.history)
      ? record.history.filter(
          (id): id is string => typeof id === "string" && openIds.has(id)
        )
      : [...usedAt.entries()]
          .filter(([id]) => openIds.has(id))
          .sort(([, a], [, b]) => b - a)
          .map(([id]) => id);
    return { tabs: kept, history: [...new Set(stored)] };
  } catch {
    return EMPTY_LIBRARY_TABS;
  }
}

// One store per signed-in user; tabs live in localStorage under the user id.
const STORAGE_KEY_PREFIX = "onyx:libraryTabs:";
const listeners = new Set<() => void>();
let storeUserId: string | null = null;
let current: LibraryTabsState = EMPTY_LIBRARY_TABS;

function storageKey(userId: string): string {
  return STORAGE_KEY_PREFIX + userId;
}

/** Points the store at a user's tabs, loading them once. */
export function selectLibraryTabsUser(userId: string): void {
  if (storeUserId === userId) return;
  storeUserId = userId;
  let raw: string | null = null;
  try {
    raw = window.localStorage.getItem(storageKey(userId));
  } catch {
    // Blocked storage: tabs hold for this page only.
  }
  current = parseLibraryTabs(raw);
  for (const listener of listeners) listener();
}

export function getLibraryTabs(): LibraryTabsState {
  return current;
}

export function getServerLibraryTabs(): LibraryTabsState {
  return EMPTY_LIBRARY_TABS;
}

export function subscribeLibraryTabs(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Applies a change, stores it and tells the subscribers. */
export function updateLibraryTabs(
  change: (state: LibraryTabsState) => LibraryTabsState
): void {
  const next = change(current);
  if (next === current) return;
  current = next;
  if (storeUserId !== null) {
    try {
      window.localStorage.setItem(
        storageKey(storeUserId),
        JSON.stringify(next)
      );
    } catch {
      // Blocked or full storage: tabs hold for this page only.
    }
  }
  for (const listener of listeners) listener();
}

/** For tests: forget the loaded user and tabs. */
export function resetLibraryTabsStore(): void {
  storeUserId = null;
  current = EMPTY_LIBRARY_TABS;
}
