// No client imports: the server builds this URL too, to preload it.

/** Messages of the current branch that one page of a chat holds. */
export const CHAT_PAGE_SIZE = 20;

/**
 * URL of a page of a chat: its last messages, or those before a message.
 * With `shared`, the server returns the chat only when its owner shared it,
 * also to a user who does not own it.
 */
export function chatPageUrl(
  sessionId: string,
  {
    beforeMessageId,
    shared = false,
  }: { beforeMessageId?: number; shared?: boolean } = {}
): string {
  const params = new URLSearchParams({ limit: String(CHAT_PAGE_SIZE) });
  if (beforeMessageId !== undefined) {
    params.set("before_message_id", String(beforeMessageId));
  }
  if (shared) params.set("is_shared", "true");
  return `/api/chat/get-chat-session/${sessionId}?${params}`;
}
