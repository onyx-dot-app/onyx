import { isJsonObject, type JsonValue } from "@/lib/json";

// The route of one-use websocket auth tokens. Its response mirrors
// `WSTokenResponse` in backend/onyx/server/manage/voice/user_api.py.
const WS_TOKEN_ROUTE = "/api/voice/ws-token";

/** A one-use token that authenticates one websocket connect for 60 seconds. */
export async function fetchWebSocketToken(
  signal?: AbortSignal
): Promise<string> {
  const response = await fetch(WS_TOKEN_ROUTE, {
    method: "POST",
    credentials: "include",
    signal,
  });
  if (!response.ok)
    throw new Error("Failed to get WebSocket authentication token");
  const body: JsonValue = await response.json();
  if (!isJsonObject(body) || typeof body.token !== "string")
    throw new Error("The WebSocket token response has no token");
  return body.token;
}

/**
 * Whether the page is in a frame, such as in the Chrome extension's side
 * panel, where the browser may send no cookie on a websocket.
 */
export function pageIsFramed(): boolean {
  return window.self !== window.top;
}
