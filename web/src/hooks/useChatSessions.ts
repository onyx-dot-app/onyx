"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import useSWRInfinite from "swr/infinite";
import { setChatSessionPinned as requestChatSessionPinned } from "@/app/app/services/lib";
import { ChatSession, ChatSessionSharedStatus } from "@/app/app/types";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { MinimalAgent } from "@/lib/agents/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useAgents } from "@/lib/agents/hooks";
import { useActiveProject } from "@/lib/projects/hooks";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import { useUnseenRuns } from "@/lib/chat/runStatus";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";

const PAGE_SIZE = 50;
const MIN_LOADING_DURATION_MS = 500;

interface ChatSessionsResponse {
  sessions: ChatSession[];
  has_more: boolean;
  // Only the first page has it, and an older API has none.
  pinned_sessions?: ChatSession[];
}

export interface PendingChatSessionParams {
  chatSessionId: string;
  personaId: number;
  projectId?: number | null;
}

interface UseChatSessionsOutput {
  chatSessions: ChatSession[];
  /** The chats that the user pinned, newest pin first, also a project's. */
  pinnedChatSessions: ChatSession[];
  /** `chatSessions` without the pinned chats: what Recents shows. */
  recentChatSessions: ChatSession[];
  /** Pins a chat or removes its pin. The lists change at once, and go back
   *  when the server refuses, which also throws. */
  setChatSessionPinned: (
    chatSession: ChatSession,
    pinned: boolean
  ) => Promise<void>;
  currentChatSessionId: string | null;
  currentChatSession: ChatSession | null;
  agentForCurrentChatSession: MinimalAgent | null;
  isLoading: boolean;
  error: any;
  refreshChatSessions: () => Promise<ChatSessionsResponse[] | undefined>;
  addPendingChatSession: (params: PendingChatSessionParams) => void;
  removeSession: (sessionId: string) => void;
  hasMore: boolean;
  isLoadingMore: boolean;
  loadMore: () => void;
}

// ---------------------------------------------------------------------------
// Shared module-level store for pending chat sessions
// ---------------------------------------------------------------------------
// Pending sessions are optimistic new sessions shown in the sidebar before
// the server returns them. This must be module-level so all hook instances
// (sidebar, ChatButton, etc.) share the same state.

const pendingSessionsStore = {
  sessions: new Map<string, ChatSession>(),
  listeners: new Set<() => void>(),
  cachedSnapshot: [] as ChatSession[],

  add(session: ChatSession) {
    this.sessions.set(session.id, session);
    this.updateSnapshot();
    this.notify();
  },

  remove(sessionId: string) {
    if (this.sessions.delete(sessionId)) {
      this.updateSnapshot();
      this.notify();
    }
  },

  has(sessionId: string): boolean {
    return this.sessions.has(sessionId);
  },

  subscribe(listener: () => void) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  },

  notify() {
    this.listeners.forEach((listener) => listener());
  },

  updateSnapshot() {
    this.cachedSnapshot = Array.from(this.sessions.values());
  },

  getSnapshot(): ChatSession[] {
    return this.cachedSnapshot;
  },
};

// Stable empty array for SSR
const EMPTY_SESSIONS: ChatSession[] = [];

function usePendingSessions(): ChatSession[] {
  return useSyncExternalStore(
    (callback) => pendingSessionsStore.subscribe(callback),
    () => pendingSessionsStore.getSnapshot(),
    () => EMPTY_SESSIONS
  );
}

function useFindAgentForCurrentChatSession(
  currentChatSession: ChatSession | null
): MinimalAgent | null {
  const { agents } = useAgents();
  const appPosition = useAppPosition();

  let agentIdToFind: number;

  // This could be an alreaady existing chat session.
  if (currentChatSession) {
    agentIdToFind = currentChatSession.persona_id;
  } else if (appPosition.isNewSession()) {
    agentIdToFind = DEFAULT_AGENT_ID;
  } else {
    const agentId = appPosition.agent();
    if (agentId !== null) agentIdToFind = agentId;
  }

  return agents.find((agent) => agent.id === agentIdToFind) ?? null;
}

export default function useChatSessions(): UseChatSessionsOutput {
  const getKey = (
    pageIndex: number,
    previousPageData: ChatSessionsResponse | null
  ): string | null => {
    if (previousPageData && !previousPageData.has_more) return null;

    // First page — no cursor
    if (pageIndex === 0) {
      return `${SWR_KEYS.chatSessions}?page_size=${PAGE_SIZE}`;
    }

    const lastSession =
      previousPageData!.sessions[previousPageData!.sessions.length - 1];
    if (!lastSession) return null;

    const params = new URLSearchParams({
      page_size: PAGE_SIZE.toString(),
      before: lastSession.time_updated,
    });
    return `${SWR_KEYS.chatSessions}?${params.toString()}`;
  };

  const { data, error, setSize, mutate } = useSWRInfinite<ChatSessionsResponse>(
    getKey,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateIfStale: false,
      revalidateFirstPage: true,
      revalidateAll: false,
      dedupingInterval: 30000,
    }
  );

  const appPosition = useAppPosition();
  const activeProject = useActiveProject();
  const pendingSessions = usePendingSessions();

  const allFetchedSessions = useMemo(
    () => (data ? data.flatMap((page) => page.sessions) : []),
    [data]
  );

  const hasMore = useMemo(() => {
    if (!data || data.length === 0) return false;
    const lastPage = data[data.length - 1];
    return lastPage ? lastPage.has_more : false;
  }, [data]);

  const [isLoadingMore, setIsLoadingMore] = useState(false);

  const loadMore = useCallback(async () => {
    if (isLoadingMore || !hasMore) return;

    setIsLoadingMore(true);
    const loadStart = Date.now();

    try {
      await setSize((s) => s + 1);

      // Enforce minimum loading duration to avoid skeleton flash
      const elapsed = Date.now() - loadStart;
      if (elapsed < MIN_LOADING_DURATION_MS) {
        await new Promise((r) =>
          setTimeout(r, MIN_LOADING_DURATION_MS - elapsed)
        );
      }
    } catch (err) {
      console.error("Failed to load more chat sessions:", err);
    } finally {
      setIsLoadingMore(false);
    }
  }, [isLoadingMore, hasMore, setSize]);

  useEffect(() => {
    const fetchedIds = new Set(allFetchedSessions.map((s) => s.id));
    pendingSessions.forEach((pending) => {
      if (fetchedIds.has(pending.id)) {
        pendingSessionsStore.remove(pending.id);
      }
    });
  }, [allFetchedSessions, pendingSessions]);

  // Merge fetched sessions with pending sessions.
  // This ensures pending sessions persist across SWR revalidations.
  const chatSessions = useMemo(() => {
    const fetchedIds = new Set(allFetchedSessions.map((s) => s.id));

    const remainingPending = pendingSessions.filter(
      (pending) => !fetchedIds.has(pending.id)
    );

    // Pending sessions go first (most recent), then fetched sessions
    return [...remainingPending, ...allFetchedSessions];
  }, [allFetchedSessions, pendingSessions]);

  const pinnedChatSessions = data?.[0]?.pinned_sessions ?? EMPTY_SESSIONS;
  const recentChatSessions = useMemo(() => {
    if (pinnedChatSessions.length === 0) return chatSessions;
    const pinnedIds = new Set(pinnedChatSessions.map((s) => s.id));
    return chatSessions.filter((s) => !pinnedIds.has(s.id));
  }, [chatSessions, pinnedChatSessions]);

  const currentChatSessionId = appPosition.chat();

  // `chatSessions` is the Recents feed, which excludes project chats on purpose
  // (`only_non_project_chats` defaults to true on the server). Fall back to the
  // owning project's session list so a project chat still resolves — otherwise
  // the header actions, document title, and agent lookup all see `null`.
  const currentChatSession = useMemo(() => {
    if (!currentChatSessionId) return null;
    return (
      chatSessions.find(
        (chatSession) => chatSession.id === currentChatSessionId
      ) ??
      pinnedChatSessions.find(
        (chatSession) => chatSession.id === currentChatSessionId
      ) ??
      activeProject?.chat_sessions.find(
        (chatSession) => chatSession.id === currentChatSessionId
      ) ??
      null
    );
  }, [chatSessions, pinnedChatSessions, activeProject, currentChatSessionId]);

  const agentForCurrentChatSession =
    useFindAgentForCurrentChatSession(currentChatSession);

  const addPendingChatSession = useCallback(
    ({ chatSessionId, personaId, projectId }: PendingChatSessionParams) => {
      // Don't add sessions that belong to a project
      if (projectId != null) return;

      // Don't add if already in pending store (duplicates are also filtered during merge)
      if (pendingSessionsStore.has(chatSessionId)) return;

      const now = new Date().toISOString();
      pendingSessionsStore.add({
        id: chatSessionId,
        name: "",
        persona_id: personaId,
        time_created: now,
        time_updated: now,
        shared_status: ChatSessionSharedStatus.Private,
        project_id: projectId ?? null,
        current_alternate_model: "",
        current_temperature_override: null,
        current_reasoning_effort_override: null,
      });
    },
    []
  );

  const removeSession = useCallback(
    (sessionId: string) => {
      pendingSessionsStore.remove(sessionId);
      useChatSessionStore.getState().suppressRunMarkers(sessionId);
      useUnseenRuns.getState().markSeen(sessionId);
      mutate(
        (pages) =>
          pages?.map((page) => ({
            ...page,
            sessions: page.sessions.filter((s) => s.id !== sessionId),
            pinned_sessions: page.pinned_sessions?.filter(
              (s) => s.id !== sessionId
            ),
          })),
        { revalidate: false }
      );
    },
    [mutate]
  );

  const refreshChatSessions = useCallback(() => mutate(), [mutate]);

  const setChatSessionPinned = useCallback(
    async (chatSession: ChatSession, pinned: boolean) => {
      await mutate(
        async () => {
          await requestChatSessionPinned(chatSession.id, pinned);
          return undefined;
        },
        {
          optimisticData: (pages) =>
            (pages ?? []).map((page, index) => {
              if (index !== 0) return page;
              const others = (page.pinned_sessions ?? []).filter(
                (s) => s.id !== chatSession.id
              );
              const pin = {
                ...chatSession,
                pinned_at: new Date().toISOString(),
              };
              return {
                ...page,
                pinned_sessions: pinned ? [pin, ...others] : others,
              };
            }),
          rollbackOnError: true,
          populateCache: false,
          revalidate: true,
        }
      );
    },
    [mutate]
  );

  return {
    chatSessions,
    pinnedChatSessions,
    recentChatSessions,
    setChatSessionPinned,
    currentChatSessionId,
    currentChatSession,
    agentForCurrentChatSession,
    isLoading: !error && !data,
    error,
    refreshChatSessions,
    addPendingChatSession,
    removeSession,
    hasMore,
    isLoadingMore,
    loadMore,
  };
}
