import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { chatPageUrl } from "@/lib/chat/pageUrl";

// A request older than this may miss a change to the chat, so the open makes
// its own.
const MAX_AGE_MS = 5000;

const requests = new Map<string, Promise<Response>>();

/**
 * Starts the request for a chat's latest page before the chat opens, as when
 * the pointer rests on its link, so the open does not wait for the request.
 */
export function prefetchChatPage(chatId: string): void {
  // A chat that the store has shows at once, and its open refreshes it.
  if (useChatSessionStore.getState().sessions.has(chatId)) return;
  if (requests.has(chatId)) return;
  const request = fetch(chatPageUrl(chatId));
  const drop = () => {
    if (requests.get(chatId) === request) requests.delete(chatId);
  };
  // A failed request is dropped so that the open tries again.
  request.then((response) => {
    if (!response.ok) drop();
  }, drop);
  requests.set(chatId, request);
  window.setTimeout(drop, MAX_AGE_MS);
}

/** The request `prefetchChatPage` started for the chat, once. */
export function takeChatPagePrefetch(
  chatId: string
): Promise<Response> | undefined {
  const request = requests.get(chatId);
  requests.delete(chatId);
  return request;
}
