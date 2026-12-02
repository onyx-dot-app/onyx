import type { ProxyConfig } from "./config.ts";
import type { ChatContext } from "./types.ts";

export type JsonValue =
  | string
  | number
  | boolean
  | null
  | JsonValue[]
  | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: JsonValue };

export interface RewriteInput {
  body: JsonObject;
  config: ProxyConfig;
  chatContext: ChatContext;
}

export class BadRequestError extends Error {}

export interface Route {
  method: "GET" | "POST" | "DELETE";
  pattern: RegExp;
  /** The route can run tools, so it gets the user's chat context. */
  usesChatContext: boolean;
  /** Builds the body sent to Onyx. Routes without it send no body. */
  rewriteBody?: (input: RewriteInput) => JsonObject;
}

// Session, approval and question IDs are UUIDs. Anything else could walk the
// path to another Onyx endpoint.
const ID = "([0-9a-fA-F-]{36})";

// The fields the widget sends. Everything else is dropped, so a user cannot
// switch the model, the tools or the agent through the proxy.
const SEND_MESSAGE_FIELDS = [
  "message",
  "chat_session_id",
  "parent_message_id",
  "origin",
  "include_citations",
];
const FEEDBACK_FIELDS = ["chat_message_id", "is_positive"];

function pick(body: JsonObject, fields: string[]): JsonObject {
  const picked: JsonObject = {};
  for (const field of fields) {
    const value = body[field];
    if (value !== undefined) picked[field] = value;
  }
  return picked;
}

function withChatContext(
  body: JsonObject,
  chatContext: ChatContext,
  { includeAdditionalContext }: { includeAdditionalContext: boolean }
): JsonObject {
  // Values from the widget never reach Onyx; only the proxy sets these.
  const { mcp_headers: _mcpHeaders, additional_context: _context, ...rest } =
    body;
  const result: JsonObject = { ...rest };
  if (chatContext.mcpHeaders && Object.keys(chatContext.mcpHeaders).length) {
    result.mcp_headers = chatContext.mcpHeaders;
  }
  if (includeAdditionalContext && chatContext.additionalContext) {
    result.additional_context = chatContext.additionalContext;
  }
  return result;
}

export const ROUTES: Route[] = [
  {
    method: "POST",
    pattern: /^\/chat\/create-chat-session$/,
    usesChatContext: false,
    rewriteBody: ({ body, config }): JsonObject => {
      if (config.agentId !== null) return { persona_id: config.agentId };
      if (typeof body.persona_id === "number") {
        return { persona_id: body.persona_id };
      }
      return {};
    },
  },
  {
    method: "POST",
    pattern: /^\/chat\/send-chat-message$/,
    usesChatContext: true,
    rewriteBody: ({ body, chatContext }) => {
      // Without a session, Onyx would create one on the default agent and
      // skip the agent that create-chat-session enforces.
      if (typeof body.chat_session_id !== "string") {
        throw new BadRequestError("chat_session_id is required");
      }
      return withChatContext(pick(body, SEND_MESSAGE_FIELDS), chatContext, {
        includeAdditionalContext: true,
      });
    },
  },
  {
    method: "GET",
    pattern: new RegExp(`^/chat/chat-session/${ID}/status$`),
    usesChatContext: false,
  },
  {
    method: "GET",
    pattern: new RegExp(`^/chat/chat-session/${ID}/resume-stream$`),
    usesChatContext: false,
  },
  {
    method: "GET",
    pattern: new RegExp(`^/chat/get-chat-session/${ID}$`),
    usesChatContext: false,
  },
  {
    method: "POST",
    pattern: new RegExp(`^/chat/approvals/${ID}/decision$`),
    usesChatContext: true,
    // A decision can resume the response, which calls MCP tools again.
    rewriteBody: ({ body, chatContext }) =>
      withChatContext(body, chatContext, { includeAdditionalContext: false }),
  },
  {
    method: "POST",
    pattern: new RegExp(`^/chat/question-requests/${ID}/answers$`),
    usesChatContext: true,
    rewriteBody: ({ body, chatContext }) =>
      withChatContext(body, chatContext, { includeAdditionalContext: false }),
  },
  {
    method: "POST",
    pattern: /^\/chat\/create-chat-message-feedback$/,
    usesChatContext: false,
    rewriteBody: ({ body }) => pick(body, FEEDBACK_FIELDS),
  },
  {
    method: "DELETE",
    pattern: /^\/chat\/remove-chat-message-feedback$/,
    usesChatContext: false,
  },
];

export function findRoute(method: string, path: string): Route | null {
  return (
    ROUTES.find((route) => route.method === method && route.pattern.test(path)) ??
    null
  );
}
