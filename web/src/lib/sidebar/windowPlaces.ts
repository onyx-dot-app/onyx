import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { SIDEBAR_WINDOWS, type SidebarWindow } from "@/lib/sidebar/utils";

/** The last page of each rail window in this browser tab: path and query. */
export type WindowPlaces = Partial<Record<SidebarWindow, string>>;

// Per browser tab, so two tabs keep their own places; a reload keeps them.
const STORAGE_KEY_PREFIX = "onyx:sidebarWindowPlace:";
const NO_PLACES: WindowPlaces = {};

let places: WindowPlaces | null = null;
const listeners = new Set<() => void>();

export function getWindowPlaces(): WindowPlaces {
  if (places === null) {
    places = {};
    try {
      for (const windowName of SIDEBAR_WINDOWS) {
        const href = window.sessionStorage.getItem(
          STORAGE_KEY_PREFIX + windowName
        );
        if (href) places[windowName] = href;
      }
    } catch {
      // Blocked storage: the places hold for this page only.
    }
  }
  return places;
}

/** No places while rendering on the server, so links hydrate as rendered. */
export function getServerWindowPlaces(): WindowPlaces {
  return NO_PLACES;
}

export function subscribeWindowPlaces(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Keeps the places that `keep` accepts, and stores only what changed. */
function update(
  keep: (windowName: SidebarWindow, href: string) => boolean,
  add?: { windowName: SidebarWindow; href: string }
) {
  const current = getWindowPlaces();
  const next: WindowPlaces = {};
  for (const windowName of SIDEBAR_WINDOWS) {
    const href = current[windowName];
    if (href !== undefined && keep(windowName, href)) next[windowName] = href;
  }
  if (add) next[add.windowName] = add.href;
  const changed = SIDEBAR_WINDOWS.filter(
    (windowName) => next[windowName] !== current[windowName]
  );
  if (changed.length === 0) return;
  places = next;
  for (const windowName of changed) {
    const href = next[windowName];
    const key = STORAGE_KEY_PREFIX + windowName;
    try {
      if (href) window.sessionStorage.setItem(key, href);
      else window.sessionStorage.removeItem(key);
    } catch {
      // Blocked or full storage: this place holds for this page only.
    }
  }
  for (const listener of listeners) listener();
}

/** Makes `href` the window's place. A page is one window's place, so a page
 * that moves to another window (a scheduled run's chat, once its run is
 * known) leaves the first. */
export function rememberWindowPlace(windowName: SidebarWindow, href: string) {
  update((_, place) => place !== href, { windowName, href });
}

/** Forgets the window's place if it is `href`. */
export function forgetWindowPlace(windowName: SidebarWindow, href: string) {
  update((name, place) => name !== windowName || place !== href);
}

/** Forgets every place that shows the chat (any chat, with no id), e.g.
 * once it is deleted. */
export function forgetChatPlaces(chatSessionId?: string) {
  update((_, href) => {
    const chatId = new URL(href, window.location.origin).searchParams.get(
      SEARCH_PARAM_NAMES.CHAT_ID
    );
    return (
      chatId === null ||
      (chatSessionId !== undefined && chatId !== chatSessionId)
    );
  });
}

/** Forgets every place, e.g. on logout, so the next user starts fresh. */
export function clearWindowPlaces() {
  update(() => false);
}
