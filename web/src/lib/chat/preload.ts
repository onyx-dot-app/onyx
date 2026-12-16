import { headers } from "next/headers";
import { preload } from "react-dom";
import { chatPageUrl } from "@/lib/chat/pageUrl";
import { SWR_KEYS } from "@/lib/swr-keys";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";

/**
 * Starts the requests that the chat waits for, from the document itself: the
 * browser sends them while it downloads the scripts, and the page's own
 * `fetch` of the same URL takes the response. Only a document load preloads;
 * on a navigation inside the app the page has its data or fetches it itself.
 */
export async function preloadChatRequests(
  searchParams: Record<string, string>
): Promise<void> {
  // Next hides the RSC header from page code. Only the document consumes
  // these preloads on mount. During a send, an unused preload can supply
  // the empty chat to a later refresh even with cache: "no-store".
  if ((await headers()).get("sec-fetch-dest") !== "document") return;
  const urls: string[] = [
    // The app renders nothing before it has the user and the auth type.
    SWR_KEYS.me,
    SWR_KEYS.authType,
    SWR_KEYS.settings,
    SWR_KEYS.enterpriseSettings,
    SWR_KEYS.agents,
    SWR_KEYS.llmProviders,
  ];
  const chatId = searchParams[SEARCH_PARAM_NAMES.CHAT_ID];
  if (chatId && /^[0-9a-f-]{36}$/i.test(chatId)) {
    urls.push(chatPageUrl(chatId), SWR_KEYS.pendingChatMessages(chatId));
  }
  for (const url of urls) {
    preload(url, { as: "fetch", crossOrigin: "anonymous" });
  }
}
