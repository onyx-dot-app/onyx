"use client";

import {
  useState,
  useEffect,
  useCallback,
  useMemo,
  useRef,
  useSyncExternalStore,
} from "react";
import useSWRInfinite from "swr/infinite";
import type { PinnedHostedPage } from "@onyx-ai/shared/api";
import { usePinnedHostedPages } from "@/lib/hostedPages/hooks";
import { useSettings } from "@/lib/settings/hooks";
import useChatSessions from "@/hooks/useChatSessions";
import { useProjects } from "@/lib/projects/hooks";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { ChatSearchResponse, type ChatSession } from "@/app/app/types";
import { UNNAMED_CHAT } from "@/lib/constants";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { Route } from "next";
import {
  isAppRoute,
  type LinkProps,
  useNavigation,
  usePathname,
  useSearchParams,
  useUrl,
} from "@opal/navigation";
import { useUser } from "@/providers/UserProvider";
import { getFirstPermittedAdminRoute } from "@/lib/permissions/utils";
import { customizeTabHref } from "@/lib/customize/paths";
import { useAgentsOnlyCustomize } from "@/lib/customize/hooks";
import { SCHEDULED_TASKS_PATH } from "@/lib/scheduledTasks/paths";
import { appPositionOf, useAppPosition } from "@/lib/navigation/hooks";
import { useResetNewSession } from "@/lib/shortcuts/hooks";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  hasSidebar,
  sidebarWindow,
  type SidebarWindow,
} from "@/lib/sidebar/utils";
import {
  forgetWindowPlace,
  getServerWindowPlaces,
  getWindowPlaces,
  rememberWindowPlace,
  subscribeWindowPlaces,
} from "@/lib/sidebar/windowPlaces";
import { useScheduledRunOfChat } from "@/lib/scheduledTasks/hooks";
import { ONE_SHOT_SEARCH_PARAMS } from "@/app/app/services/searchParams";

/** The rail window shown now. A scheduled run's chat is in the Scheduled
 * window. */
export function useSidebarWindow(): SidebarWindow {
  const urlWindow = useUrl(windowOfUrl);
  // The run that a chat belongs to is data, which comes after the URL.
  const runTaskId = useScheduledRunTaskId();
  return urlWindow === "chat" && runTaskId ? "scheduled" : urlWindow;
}

function windowOfUrl(url: string): SidebarWindow {
  const [pathname = "", query = ""] = url.split("?");
  const position = appPositionOf(pathname, new URLSearchParams(query));
  if (
    pathname === "/app" &&
    position.location === "chat" &&
    position.scheduledTaskId
  ) {
    return "scheduled";
  }
  return sidebarWindow(pathname);
}

/** A link to a fresh new session, optionally with its input filled in. A
 * click clears the session being left, as the New Session tab does; a link
 * with an input leaves the composer in Chat mode. */
export function useNewSessionLink(): (userPrompt?: string) => LinkProps {
  const appPosition = useAppPosition();
  const resetNewSession = useResetNewSession();
  return (userPrompt) => {
    const newSession = appPosition.linkToNewSession(userPrompt);
    return {
      href: newSession.href,
      onClick: (event) => {
        const handledBefore = event.defaultPrevented;
        newSession.onClick(event);
        if (!handledBefore && event.defaultPrevented) {
          resetNewSession(userPrompt === undefined ? undefined : "chat");
        }
      },
    };
  };
}

/**
 * Each window's home: where its rail tab goes while the window is shown, and
 * where the sidebar's logo and the New Session tab go. Chats' home is a new
 * session; on a new session, it clears the query shown.
 */
export function useWindowHomes(): Record<SidebarWindow, LinkProps> {
  const navigation = useNavigation();
  const newSessionLink = useNewSessionLink();
  const { adminCapabilities } = useUser();
  const agentsOnly = useAgentsOnlyCustomize();
  const page = (path: Route) => navigation.linkTo(path, { scroll: false });
  return {
    chat: newSessionLink(),
    scheduled: page(SCHEDULED_TASKS_PATH),
    // The first page of each, not the index route that redirects to it: the
    // sidebar selects the tab of the URL that the click wrote.
    customize: page(customizeTabHref(agentsOnly ? "agents" : "skills")),
    settings: page("/app/settings/account"),
    admin: page(getFirstPermittedAdminRoute(adminCapabilities)),
  };
}

/**
 * Records the page shown now as its rail window's last page in this browser
 * tab, so the window's tab returns there. It skips an incognito chat, which
 * ends once left, and a shared chat, which is not the user's. A chat is
 * recorded once its load and run lookup tell its kind and window. The place
 * drops the page's one-shot params. The rail mounts it, so pages without the
 * rail record nothing.
 */
export function useRecordWindowPlace(): void {
  const pathname = usePathname();
  const activeWindow = useSidebarWindow();
  const query = new URLSearchParams(useSearchParams());
  for (const name of ONE_SHOT_SEARCH_PARAMS) query.delete(name);
  const search = query.toString();
  const appPosition = useAppPosition();
  const chatId = appPosition.chat();
  // Undefined until the chat's load sets it.
  const incognito = useChatSessionStore((state) =>
    chatId === null ? false : state.sessions.get(chatId)?.incognito
  );
  const { isLoading: runLoading } = useScheduledRunOfChat(chatId);
  const href = search ? `${pathname}?${search}` : pathname;
  const known = incognito !== undefined && !runLoading;
  const kept = incognito === false && !appPosition.isSharedChat();
  // The rail stays mounted while the app moves to a page without it, such as
  // the sign-in page after a sign-out. That page is no window's place.
  const railPage = hasSidebar(pathname);
  useEffect(() => {
    if (!known || !railPage) return;
    if (kept) rememberWindowPlace(activeWindow, href);
    else forgetWindowPlace(activeWindow, href);
  }, [activeWindow, href, known, kept, railPage]);
}

/** While `gone` is true, the page shown is no place to come back to: a page
 * whose item was removed, or a URL that matches nothing. The window's place
 * is forgotten if it is this page, so the rail's button for the window opens
 * its first page instead. */
export function useForgetGonePlace(gone: boolean): void {
  const pathname = usePathname();
  useEffect(() => {
    if (!gone) return;
    const windowName = sidebarWindow(pathname);
    const place = getWindowPlaces()[windowName];
    if (
      place !== undefined &&
      new URL(place, window.location.origin).pathname === pathname
    )
      forgetWindowPlace(windowName, place);
  }, [gone, pathname]);
}

/**
 * The task of the scheduled run whose chat is open, or null. The URL names it
 * when the app opened the run, so the window switches at once; any other way
 * in (a reload, a copied link) waits for the run lookup the banner makes.
 */
export function useScheduledRunTaskId(): string | null {
  const appPosition = useAppPosition();
  const { data: run } = useScheduledRunOfChat(appPosition.chat());
  return appPosition.scheduledRunTask() ?? run?.task_id ?? null;
}

/**
 * Whether the output panel shown belongs to the user's current chat, which
 * the panel shortcut toggles: an open chat of the user's own. A new session
 * or a project has no panel, and a shared chat's panel is its own, while the
 * store can still name the last private chat.
 */
export function useChatPanelShown(): boolean {
  const appPosition = useAppPosition();
  // The store selects a new chat only after the route does; until then its
  // current session is the previous chat, whose panel is not on screen.
  const currentSessionId = useChatSessionStore(
    (state) => state.currentSessionId
  );
  return (
    appPosition.isChat() &&
    !appPosition.isSharedChat() &&
    currentSessionId === appPosition.chat()
  );
}

/**
 * Returns whether the app logo should remain visible in the sidebar when it
 * is folded. When an enterprise `logo_display_style` of `"name_only"` is
 * configured, the logo is hidden in the folded state so only the text name
 * would be shown — but since there's no room for text when folded, the logo
 * is suppressed entirely in that case.
 */
export function useShowLogoWhenFolded(): boolean {
  const settings = useSettings();
  return settings.enterprise?.logo_display_style !== "name_only";
}

interface FilterableChat {
  id: string;
  label: string;
  time: string;
}

interface UseChatSearchOptimisticOptions {
  searchQuery: string;
  /** When `false`, no API calls are made and the hook returns only locally
   *  cached data. Defaults to `true`. */
  enabled?: boolean;
}

interface UseChatSearchOptimisticResult {
  /** Merged, deduplicated, sorted list of matching chats. */
  results: FilterableChat[];
  /** `true` while the first API page is loading. */
  isSearching: boolean;
  /** `true` when there are additional pages to fetch. */
  hasMore: boolean;
  /** Fetches the next page of results. */
  fetchMore: () => Promise<void>;
  /** `true` while a subsequent (non-first) page is loading. */
  isLoadingMore: boolean;
  /** Attach to the sentinel element to trigger infinite scroll. */
  sentinelRef: React.RefObject<HTMLDivElement | null>;
}

const PAGE_SIZE = 20;
const DEBOUNCE_MS = 300;

function transformApiResponse(response: ChatSearchResponse): FilterableChat[] {
  const chats: FilterableChat[] = [];
  for (const group of response.groups) {
    for (const chat of group.chats) {
      chats.push({
        id: chat.id,
        label: chat.name || UNNAMED_CHAT,
        time: chat.time_created,
      });
    }
  }
  return chats;
}

function filterLocalSessions(
  sessions: FilterableChat[],
  searchQuery: string
): FilterableChat[] {
  if (!searchQuery.trim()) return sessions;
  const term = searchQuery.toLowerCase();
  return sessions.filter((chat) => chat.label.toLowerCase().includes(term));
}

/**
 * Optimistic search over chat sessions and projects.
 *
 * The hook immediately returns results from the already-cached SWR data
 * (instant display), then replaces them with paginated API results as they
 * arrive. While no SWR data is available the hook filters the locally cached
 * sessions instead, giving a snappy feel even on slow connections.
 *
 * Infinite scroll is driven by an `IntersectionObserver` attached to the
 * `sentinelRef` element — place it at the bottom of the result list.
 */
export default function useChatSearchOptimistic(
  options: UseChatSearchOptimisticOptions
): UseChatSearchOptimisticResult {
  const { searchQuery, enabled = true } = options;

  const [debouncedQuery, setDebouncedQuery] = useState(searchQuery);
  const sentinelRef = useRef<HTMLDivElement | null>(null);

  const { chatSessions } = useChatSessions();
  const { projects } = useProjects();

  const fallbackSessions = useMemo<FilterableChat[]>(() => {
    const chatMap = new Map<string, FilterableChat>();

    for (const chat of chatSessions) {
      chatMap.set(chat.id, {
        id: chat.id,
        label: chat.name || UNNAMED_CHAT,
        time: chat.time_updated || chat.time_created,
      });
    }

    for (const project of projects) {
      for (const chat of project.chat_sessions) {
        chatMap.set(chat.id, {
          id: chat.id,
          label: chat.name || UNNAMED_CHAT,
          time: chat.time_updated || chat.time_created,
        });
      }
    }

    return Array.from(chatMap.values()).sort(
      (a, b) => new Date(b.time).getTime() - new Date(a.time).getTime()
    );
  }, [chatSessions, projects]);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(searchQuery), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  const getKey = useCallback(
    (pageIndex: number, previousPageData: ChatSearchResponse | null) => {
      if (!enabled) return null;
      if (previousPageData && !previousPageData.has_more) return null;

      const page = pageIndex + 1;
      const params = new URLSearchParams();
      params.set("page", page.toString());
      params.set("page_size", PAGE_SIZE.toString());
      if (debouncedQuery.trim()) params.set("query", debouncedQuery);

      return `${SWR_KEYS.chatSearch}?${params.toString()}`;
    },
    [enabled, debouncedQuery]
  );

  const { data, size, setSize, isValidating } =
    useSWRInfinite<ChatSearchResponse>(getKey, errorHandlingFetcher, {
      revalidateOnFocus: false,
      dedupingInterval: 30000,
      revalidateFirstPage: false,
      persistSize: true,
    });

  const swrResults = useMemo<FilterableChat[]>(() => {
    if (!data || data.length === 0) return [];

    const allChats: FilterableChat[] = [];
    for (const page of data) allChats.push(...transformApiResponse(page));

    const seen = new Set<string>();
    return allChats.filter((chat) => {
      if (seen.has(chat.id)) return false;
      seen.add(chat.id);
      return true;
    });
  }, [data]);

  const hasMore = useMemo(() => {
    if (!data || data.length === 0) return true;
    return data[data.length - 1]?.has_more ?? false;
  }, [data]);

  const results = useMemo<FilterableChat[]>(() => {
    if (swrResults.length > 0) return swrResults;
    if (searchQuery.trim())
      return filterLocalSessions(fallbackSessions, searchQuery);
    return fallbackSessions;
  }, [swrResults, fallbackSessions, searchQuery]);

  const isSearching = isValidating && size === 1;
  const isLoadingMore = isValidating && size > 1;

  const fetchMore = useCallback(async () => {
    if (!enabled || isValidating || !hasMore) return;
    await setSize(size + 1);
  }, [enabled, isValidating, hasMore, setSize, size]);

  useEffect(() => {
    const sentinel = sentinelRef.current;
    if (!sentinel || !enabled) return;

    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        if (entry?.isIntersecting && hasMore && !isValidating) fetchMore();
      },
      { root: null, rootMargin: "100px", threshold: 0 }
    );

    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [enabled, hasMore, isValidating, fetchMore]);

  return {
    results,
    isSearching,
    hasMore,
    fetchMore,
    isLoadingMore,
    sentinelRef,
  };
}

/**
 * Where a window's rail tab goes: the page the user last had in that window,
 * or the window's home while it is shown or has no such page.
 */
// Only to read the path of a stored place. The host is not used.
const APP_PLACE_BASE = "http://localhost";

export function useRailLink(): (windowName: SidebarWindow) => LinkProps {
  const navigation = useNavigation();
  const activeWindow = useSidebarWindow();
  const homes = useWindowHomes();
  const agentsOnly = useAgentsOnlyCustomize();
  const places = useSyncExternalStore(
    subscribeWindowPlaces,
    getWindowPlaces,
    getServerWindowPlaces
  );
  return (windowName) => {
    const place = places[windowName];
    // A saved signed-in Customize page would send a guest to sign in.
    const blocked =
      windowName === "customize" &&
      agentsOnly &&
      !place?.startsWith(customizeTabHref("agents"));
    return activeWindow === windowName ||
      !place ||
      !isAppRoute(place) ||
      // A stored place from before the rule above.
      !hasSidebar(new URL(place, APP_PLACE_BASE).pathname) ||
      blocked
      ? homes[windowName]
      : navigation.linkTo(place, { scroll: false });
  };
}

export type Pin = { time: number } & (
  | { kind: "chat"; chatSession: ChatSession }
  | { kind: "page"; page: PinnedHostedPage }
);

function pinTime(pinnedAt: string | null | undefined): number {
  return pinnedAt ? Date.parse(pinnedAt) : 0;
}

/** The chats and hosted pages that the user pinned, newest pin first. */
export function usePins(): Pin[] {
  const { data: pages } = usePinnedHostedPages();
  const { pinnedChatSessions } = useChatSessions();
  return [
    ...(pages ?? []).map(
      (page): Pin => ({ kind: "page", time: pinTime(page.pinned_at), page })
    ),
    ...pinnedChatSessions.map(
      (chatSession): Pin => ({
        kind: "chat",
        time: pinTime(chatSession.pinned_at),
        chatSession,
      })
    ),
  ].sort((a, b) => b.time - a.time);
}
