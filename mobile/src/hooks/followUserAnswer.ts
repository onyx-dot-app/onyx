import type { QueryClient } from "@tanstack/react-query";

import type { ChatStream } from "@/chat/interfaces";
import { recoverChatSession } from "@/hooks/useChatSessionController";
import { useChatSessionStore } from "@/state/chatSessionStore";

export function followUserAnswer(
  sessionId: string | null,
  continuation: ChatStream | null,
  serverUrl: string | null,
  queryClient: QueryClient,
  followWithoutStream?: (sessionId: string) => void,
): void {
  const store = useChatSessionStore.getState();
  if (!sessionId || store.currentSessionId !== sessionId) return;
  if (store.sessions.get(sessionId)?.abortController) {
    store.queueFollow(sessionId, continuation);
    return;
  }
  if (continuation === null && followWithoutStream) {
    followWithoutStream(sessionId);
    return;
  }
  if (continuation === null) store.updateChatState(sessionId, "settling");
  void recoverChatSession(
    sessionId,
    continuation,
    serverUrl,
    queryClient,
    new AbortController(),
  );
}
