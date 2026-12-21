"use client";

import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import { usePathname, useSearchParams } from "@opal/navigation";
import { LIBRARY_PATH, parseLibraryItemPath } from "@/lib/library/paths";
import {
  closeFileTab,
  getLibraryTabs,
  getServerLibraryTabs,
  nameFileTab,
  openFileTab,
  selectLibraryTabsUser,
  subscribeLibraryTabs,
  updateLibraryTabs,
  type LibraryTabsState,
} from "@/lib/library/tabs";
import { useWindowPlace } from "@/lib/sidebar/hooks";
import { useCurrentUser } from "@/lib/users/hooks";

export interface UseLibraryTabs {
  state: LibraryTabsState;
  /** The open file's id, or null when the Library tab is active. */
  activeId: string | null;
  /** Where the Library tab goes: the last Library list or folder page. */
  libraryUrl: string;
  /** Closes a tab; returns the URL to show, or null to stay. */
  close: (id: string) => string | null;
  rename: (id: string, name: string) => void;
}

/** The open Library tabs, kept in step with the URL. */
export function useLibraryTabs(): UseLibraryTabs {
  const { user } = useCurrentUser();
  const userId = user?.id ?? null;
  const pathname = usePathname();
  const search = useSearchParams()?.toString() ?? "";
  const state = useSyncExternalStore(
    subscribeLibraryTabs,
    getLibraryTabs,
    getServerLibraryTabs
  );
  // The rail records the Library window's place on list and folder pages only.
  const libraryUrl = useWindowPlace("library") ?? LIBRARY_PATH;
  const item = pathname ? parseLibraryItemPath(pathname) : null;
  const activeId = item?.kind === "file" ? item.id : null;
  const lastActive = useRef<string | null>(null);

  useEffect(() => {
    if (!userId || !pathname?.startsWith(LIBRARY_PATH)) return;
    selectLibraryTabsUser(userId);
    if (activeId) {
      const url = search ? `${pathname}?${search}` : pathname;
      const previous = lastActive.current;
      updateLibraryTabs((current) =>
        openFileTab(current, { id: activeId, url }, previous)
      );
    }
    lastActive.current = activeId;
  }, [activeId, pathname, search, userId]);

  const close = useCallback(
    (id: string) => {
      let next: string | null = null;
      updateLibraryTabs((current) => {
        const result = closeFileTab(current, id, activeId, libraryUrl);
        next = result.next;
        return result.state;
      });
      return next;
    },
    [activeId, libraryUrl]
  );

  const rename = useCallback((id: string, name: string) => {
    updateLibraryTabs((current) => nameFileTab(current, id, name));
  }, []);

  return { state, activeId, libraryUrl, close, rename };
}
