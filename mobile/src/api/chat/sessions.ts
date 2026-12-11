import type { ChatGoal, GoalAction } from "@onyx-ai/shared/contracts";
import { useMemo } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";

import { apiFetch } from "@/api/client";
import { QUERY_KEYS } from "@/api/query-keys";
import { useSession } from "@/state/session";
import { DEFAULT_AGENT_ID } from "@/chat/agents";
import { BackendChatSession, ChatStream } from "@/chat/interfaces";

const SESSION_CONTROL_TIMEOUT_MS = 10_000;

// Pre-creates a session so the first message sends with a real chat_session_id.
export async function createChatSession(
  personaId: number = DEFAULT_AGENT_ID,
  projectId: number | null = null,
): Promise<string> {
  const { chat_session_id } = await apiFetch<{ chat_session_id: string }>(
    "/chat/create-chat-session",
    {
      method: "POST",
      body: { persona_id: personaId, description: null, project_id: projectId },
    },
  );
  return chat_session_id;
}

// Session snapshot for hydration.
// Older servers name a running stream without `response_ids`.
function withResponseIds(stream: ChatStream | null | undefined) {
  return stream
    ? { ...stream, response_ids: stream.response_ids ?? [] }
    : stream;
}

export async function getChatSession(
  sessionId: string,
): Promise<BackendChatSession> {
  const session = await apiFetch<BackendChatSession>(
    `/chat/get-chat-session/${sessionId}`,
    { timeoutMs: SESSION_CONTROL_TIMEOUT_MS },
  );
  return {
    ...session,
    current_stream: withResponseIds(session.current_stream),
  };
}

export interface ChatSessionStatus {
  goal?: ChatGoal | null;
  is_processing: boolean;
  current_stream?: ChatStream | null;
  // Background agents run, or their queued work waits. A parked agent waits for the user, so it
  // does not count.
  has_active_subagents?: boolean;
  // Queued input or unread agent results can start a turn now; the server schedules it.
  has_startable_input?: boolean;
  approvals_version?: string;
  latest_response_id?: number | null;
}

export async function getChatSessionStatus(
  sessionId: string,
): Promise<ChatSessionStatus> {
  const status = await apiFetch<ChatSessionStatus>(
    `/chat/chat-session/${sessionId}/status`,
    { timeoutMs: SESSION_CONTROL_TIMEOUT_MS },
  );
  return { ...status, current_stream: withResponseIds(status.current_stream) };
}

export function updateChatGoal(
  sessionId: string,
  goal: ChatGoal,
  messageId: number,
  action: GoalAction,
): Promise<ChatGoal> {
  return apiFetch<ChatGoal>(`/chat/chat-session/${sessionId}/goal`, {
    method: "PATCH",
    timeoutMs: SESSION_CONTROL_TIMEOUT_MS,
    body: {
      goal_id: goal.id,
      revision: goal.revision,
      message_id: messageId,
      action,
    },
  });
}

// client abort alone leaves the backend generating
// streamId scopes Stop to one response; omitted, the backend stops whichever is in flight.
export async function stopChatSession(
  sessionId: string,
  streamId?: number,
): Promise<void> {
  const query = streamId === undefined ? "" : `?stream_id=${streamId}`;
  await apiFetch<void>(`/chat/stop-chat-session/${sessionId}${query}`, {
    method: "POST",
    timeoutMs: SESSION_CONTROL_TIMEOUT_MS,
  });
}

export async function renameChatSession(sessionId: string): Promise<void> {
  await apiFetch<{ new_name: string | null }>("/chat/rename-chat-session", {
    method: "PUT",
    body: { chat_session_id: sessionId, name: null },
  });
}

export type ChatSessionSharedStatus = "private" | "public";

// Mirrors backend `ChatSessionDetails` (get-user-chat-sessions); `name` can be
// null → the UI shows "New Chat".
export interface ChatSessionSummary {
  id: string;
  name: string | null;
  persona_id: number | null;
  time_created: string;
  time_updated: string;
  shared_status: ChatSessionSharedStatus;
  current_alternate_model: string | null;
  current_temperature_override: number | null;
}

interface ChatSessionsPage {
  sessions: ChatSessionSummary[];
  has_more: boolean;
}

const PAGE_SIZE = 50;

// Mirrors web's `useChatSessions`. Backend returns newest-first (time_updated
// DESC), so page 1 is the most recent chats; the `before` cursor (last loaded
// session's time_updated) walks into older pages. Project chats excluded (PR 6).
export function useChatSessions() {
  const serverUrl = useSession((state) => state.serverUrl);

  const query = useInfiniteQuery({
    queryKey: QUERY_KEYS.chatSessions(serverUrl),
    // No serverUrl → `getBaseUrl()` throws, so stay idle until connected.
    enabled: serverUrl !== null,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({
        page_size: String(PAGE_SIZE),
        only_non_project_chats: "true",
      });
      if (pageParam) params.set("before", pageParam);
      return apiFetch<ChatSessionsPage>(
        `/chat/get-user-chat-sessions?${params.toString()}`,
        { signal },
      );
    },
    getNextPageParam: (lastPage) => {
      if (!lastPage.has_more || lastPage.sessions.length === 0)
        return undefined;
      // `before` is exclusive, so a same-timestamp tie across a page boundary can drop a session.
      // Matches web; the compound-cursor fix stays out of scope to keep the port backend-free.
      return lastPage.sessions[lastPage.sessions.length - 1]!.time_updated;
    },
    refetchInterval: 60_000,
  });

  const sessions = useMemo(
    () => query.data?.pages.flatMap((page) => page.sessions) ?? [],
    [query.data],
  );

  return { ...query, sessions };
}
