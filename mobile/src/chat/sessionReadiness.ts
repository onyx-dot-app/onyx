import { getChatSessionStatus, ChatSessionStatus } from "@/api/chat/sessions";
import { isApiError, isAuthError } from "@/api/errors";
import { SESSION_POLL_INTERVAL_MS } from "@/chat/constants";
import { ChatStream } from "@/chat/interfaces";
import { getMessageByMessageId } from "@/chat/messageTree";
import { useChatSessionStore } from "@/state/chatSessionStore";

export type SessionWait =
  | { kind: "idle"; stale: boolean; backgroundWork: boolean }
  | { kind: "stream"; stream: ChatStream }
  | { kind: "released" };

export function savedSessionChanged(
  sessionId: string,
  status: ChatSessionStatus,
): boolean {
  const session = useChatSessionStore.getState().sessions.get(sessionId);
  return (
    (status.approvals_version !== undefined &&
      status.approvals_version !== (session?.approvalsVersion ?? "")) ||
    (status.latest_response_id != null &&
      !getMessageByMessageId(
        session?.messageTree ?? new Map(),
        status.latest_response_id,
      ))
  );
}

export async function waitForSessionIdle(
  sessionId: string,
  stillOurs: () => boolean,
  onUnconfirmed: () => void,
  follows: (streamId: number) => boolean = () => false,
): Promise<SessionWait> {
  while (stillOurs()) {
    try {
      const status = await getChatSessionStatus(sessionId);
      if (!stillOurs()) return { kind: "released" };
      if (status.is_processing === false)
        return {
          kind: "idle",
          stale: savedSessionChanged(sessionId, status),
          backgroundWork:
            status.has_active_subagents === true ||
            status.has_startable_input === true,
        };
      if (status.is_processing !== true) {
        onUnconfirmed();
      } else if (
        status.current_stream &&
        follows(status.current_stream.stream_id)
      ) {
        return { kind: "stream", stream: status.current_stream };
      }
    } catch (error) {
      if (!stillOurs()) return { kind: "released" };
      if (isAuthError(error) || (isApiError(error) && error.status === 404)) {
        throw error;
      }
      onUnconfirmed();
    }
    await new Promise((resolve) =>
      setTimeout(resolve, SESSION_POLL_INTERVAL_MS),
    );
  }
  return { kind: "released" };
}
