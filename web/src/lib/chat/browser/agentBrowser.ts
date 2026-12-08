import { openBrowserInChat } from "@/app/app/stores/useChatSessionStore";
import { isJsonObject, type JsonValue } from "@/lib/json";
import { SWR_KEYS } from "@/lib/swr-keys";

/** Whether the chat uses the user's Chrome now: it has access. */
async function usesChrome(sessionId: string): Promise<boolean> {
  try {
    const response = await fetch(SWR_KEYS.chatChromeBrowser(sessionId));
    if (!response.ok) return false;
    const body: JsonValue = await response.json();
    return isJsonObject(body) && !!body.grant;
  } catch {
    return false;
  }
}

/**
 * The agent opens a page: show the sandbox's Browser tab, unless the chat
 * uses the user's Chrome, whose pages open in Chrome. A turn binds Chrome
 * before its stream starts, so the chat's state is current here.
 */
export async function openAgentBrowser(
  sessionId: string | null
): Promise<void> {
  if (sessionId === null || (await usesChrome(sessionId))) return;
  openBrowserInChat(sessionId);
}
