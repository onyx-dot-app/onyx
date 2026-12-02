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
    for (const windowName of SIDEBAR_WINDOWS) {
      const href = window.sessionStorage.getItem(
        STORAGE_KEY_PREFIX + windowName
      );
      if (href) places[windowName] = href;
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

function save(next: WindowPlaces) {
  places = next;
  try {
    for (const windowName of SIDEBAR_WINDOWS) {
      const href = next[windowName];
      const key = STORAGE_KEY_PREFIX + windowName;
      if (href) window.sessionStorage.setItem(key, href);
      else window.sessionStorage.removeItem(key);
    }
  } catch {
    // Storage can be full or blocked; the places still hold for this page.
  }
  for (const listener of listeners) listener();
}

export function rememberWindowPlace(windowName: SidebarWindow, href: string) {
  const current = getWindowPlaces();
  if (current[windowName] !== href) save({ ...current, [windowName]: href });
}

/** Forgets the window's place if it is `href`. */
export function forgetWindowPlace(windowName: SidebarWindow, href: string) {
  const { [windowName]: place, ...rest } = getWindowPlaces();
  if (place === href) save(rest);
}

/** Forgets every place that shows the chat (any chat, with no id), e.g.
 * once it is deleted. */
export function forgetChatPlaces(chatSessionId?: string) {
  const current = getWindowPlaces();
  const kept: WindowPlaces = {};
  for (const windowName of SIDEBAR_WINDOWS) {
    const href = current[windowName];
    if (href === undefined) continue;
    const chatId = new URL(href, window.location.origin).searchParams.get(
      SEARCH_PARAM_NAMES.CHAT_ID
    );
    if (
      chatId === null ||
      (chatSessionId !== undefined && chatId !== chatSessionId)
    )
      kept[windowName] = href;
  }
  if (Object.keys(kept).length !== Object.keys(current).length) save(kept);
}
