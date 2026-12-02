import type { IncomingMessage } from "node:http";

/** The person using the widget, as your auth code identifies them. */
export interface EndUser {
  /** Stable ID for the person. The proxy logs it with each request. */
  id: string;
}

/** Per-user values the proxy adds to the chat requests it forwards. */
export interface ChatContext {
  /**
   * Text the agent sees with each message, such as the user's ID in a
   * product-analytics tool. Onyx does not save it.
   */
  additionalContext?: string;
  /**
   * Headers that Onyx sends to the agent's MCP servers for this request, such
   * as a per-user or short-lived token. Onyx does not save them.
   */
  mcpHeaders?: Record<string, string>;
}

export interface ProxyHooks {
  /**
   * Return the user who sent the request, or null to reject it with a 401.
   * `bearerToken` is the token from the widget's `tokenProvider`.
   */
  authenticate(
    request: IncomingMessage,
    bearerToken: string | null
  ): Promise<EndUser | null>;
  /** Values to add to this user's chat requests. Optional. */
  getChatContext?(user: EndUser): Promise<ChatContext>;
}
