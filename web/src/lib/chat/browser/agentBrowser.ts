import {
  openBrowserInChat,
  useChatSessionStore,
} from "@/app/app/stores/useChatSessionStore";
import { isJsonObject, type JsonValue } from "@/lib/json";
import { SWR_KEYS } from "@/lib/swr-keys";

/**
 * The browser of the chat's running turn: "chrome" when the chat has access
 * to the user's Chrome, or when its Your Chrome switch is on and no Chrome is
 * connected (the turn's Chrome tools ask the user to connect it); "sandbox"
 * otherwise; null when the read failed. A switch turned on while Chrome is
 * connected binds only at the next turn, so the running one stays sandbox.
 */
async function chatBrowser(
  sessionId: string
): Promise<"chrome" | "sandbox" | null> {
  try {
    const response = await fetch(SWR_KEYS.chatChromeBrowser(sessionId));
    // Chrome is off for the workspace, or the chat cannot use it
    if (response.status === 403 || response.status === 404) return "sandbox";
    if (!response.ok) return null;
    const body: JsonValue = await response.json();
    if (!isJsonObject(body)) return "sandbox";
    const disconnected =
      Array.isArray(body.installations) && body.installations.length === 0;
    return body.grant || (body.use_chrome === true && disconnected)
      ? "chrome"
      : "sandbox";
  } catch {
    return null;
  }
}

const panelOpen = (sessionId: string): boolean =>
  useChatSessionStore.getState().sessions.get(sessionId)?.rightPanel.mode !==
  "closed";

/**
 * The agent opens a page: show the sandbox's Browser tab, unless the chat
 * uses the user's Chrome, whose pages open in Chrome. A turn binds Chrome
 * before its stream starts, so the chat's state is current here. A failed
 * read opens nothing, and neither does a read after the user closed the panel.
 */
export async function openAgentBrowser(
  sessionId: string | null
): Promise<void> {
  if (sessionId === null) return;
  const wasOpen = panelOpen(sessionId);
  if ((await chatBrowser(sessionId)) !== "sandbox") return;
  if (wasOpen && !panelOpen(sessionId)) return;
  openBrowserInChat(sessionId);
}
