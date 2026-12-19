/**
 * The tab rules of an output panel: a tab opens at the end and becomes active,
 * a closed tab hands the active state to the most recently used open tab, tabs
 * move by index, and a few file viewers stay mounted. Options let a panel open
 * a tab after the active one, cap the open tabs, and close to a neighbour.
 */

export interface PanelTabsState<T> {
  tabs: T[];
  activeId: string | null;
  // Most recent first; only open tabs
  history: string[];
}

/** The history with `active` first, keeping only open tabs. */
function panelTabHistory<T>(
  tabs: readonly T[],
  active: string | null,
  history: readonly string[],
  idOf: (tab: T) => string
): string[] {
  const openIds = new Set(tabs.map(idOf));
  return [...new Set(active ? [active, ...history] : history)].filter((id) =>
    openIds.has(id)
  );
}

export interface OpenPanelTabOptions {
  /** A new tab goes right after the active tab, or last when none is active. */
  insertAfterActive?: boolean;
  /** Past this many tabs, the least recently used other tab closes. */
  maxTabs?: number;
  /** An open tab takes the value of `target`, for example a new URL. */
  replaceOpen?: boolean;
}

/**
 * Opens `target` at the end, unless it is open, and makes it active. The
 * options change where a new tab goes and how many tabs stay open.
 */
export function openPanelTab<T>(
  state: Pick<PanelTabsState<T>, "tabs" | "history"> & {
    activeId?: string | null;
  },
  target: T,
  idOf: (tab: T) => string,
  options: OpenPanelTabOptions = {}
): PanelTabsState<T> {
  const id = idOf(target);
  let tabs: T[];
  if (state.tabs.some((tab) => idOf(tab) === id)) {
    tabs = options.replaceOpen
      ? state.tabs.map((tab) => (idOf(tab) === id ? target : tab))
      : state.tabs;
  } else {
    const activeIndex =
      options.insertAfterActive && state.activeId != null
        ? state.tabs.findIndex((tab) => idOf(tab) === state.activeId)
        : -1;
    const at = activeIndex < 0 ? state.tabs.length : activeIndex + 1;
    tabs = [...state.tabs.slice(0, at), target, ...state.tabs.slice(at)];
  }
  let history = panelTabHistory(tabs, id, state.history, idOf);
  const { maxTabs } = options;
  if (maxTabs !== undefined && tabs.length > maxTabs) {
    // A tab with no history is older than every tab in it
    const leastRecentFirst = [
      ...tabs.map(idOf).filter((tabId) => !history.includes(tabId)),
      ...[...history].reverse(),
    ].filter((tabId) => tabId !== id);
    const evicted = new Set(
      leastRecentFirst.slice(0, tabs.length - Math.max(1, maxTabs))
    );
    tabs = tabs.filter((tab) => !evicted.has(idOf(tab)));
    history = history.filter((tabId) => !evicted.has(tabId));
  }
  return { tabs, activeId: id, history };
}

export interface ClosePanelTabOptions {
  /**
   * The tab that becomes active when the active tab closes: the most
   * recently used ("recent"), or the right neighbour, else the left one
   * ("neighbour").
   */
  next?: "recent" | "neighbour";
}

/**
 * Closes a tab. When it was active, the most recently used tab becomes
 * active, else its neighbor, before it first. With `next: "neighbour"`, the
 * tab after it becomes active, else the tab before it.
 */
export function closePanelTab<T>(
  state: PanelTabsState<T>,
  id: string,
  idOf: (tab: T) => string,
  options: ClosePanelTabOptions = {}
): PanelTabsState<T> {
  const index = state.tabs.findIndex((tab) => idOf(tab) === id);
  if (index < 0) return state;
  const tabs = state.tabs.filter((tab) => idOf(tab) !== id);
  const history = panelTabHistory(tabs, null, state.history, idOf);
  let activeId = state.activeId;
  if (state.activeId === id) {
    if (options.next === "neighbour") {
      const neighbour = tabs[Math.min(index, tabs.length - 1)];
      activeId = neighbour ? idOf(neighbour) : null;
    } else {
      const neighbor = tabs[Math.max(0, index - 1)];
      activeId = history[0] ?? (neighbor ? idOf(neighbor) : null);
    }
  }
  return {
    tabs,
    activeId,
    history: panelTabHistory(tabs, activeId, history, idOf),
  };
}

/** Moves a tab to `index` among the other tabs. */
export function movePanelTab<T>(
  tabs: readonly T[],
  id: string,
  index: number,
  idOf: (tab: T) => string
): T[] {
  const tab = tabs.find((item) => idOf(item) === id);
  if (!tab) return [...tabs];
  const moved = tabs.filter((item) => idOf(item) !== id);
  moved.splice(Math.max(0, Math.min(moved.length, index)), 0, tab);
  return moved;
}

// An output panel keeps this many file viewers mounted, so switching back to
// a recent file tab does not load its file again
const MAX_RETAINED_FILE_VIEWERS = 5;

/** The file tabs whose viewers stay mounted, from file tab IDs by recent use. */
export function retainedFileViewers(recentFirst: readonly string[]): string[] {
  return [...new Set(recentFirst)].slice(0, MAX_RETAINED_FILE_VIEWERS);
}
