// Example hooks for an agent that uses Pendo's Agent Toolkit MCP server.
// Authentication is the same as in jwt-hooks.ts. Each chat request to Onyx
// also carries the user's Pendo visitor ID in the X-Visitor-Id header.
//
// Use it with PROXY_HOOKS_MODULE=./examples/pendo-hooks.ts and APP_JWT_SECRET.
// This example assumes that the JWT `sub` is the user's Pendo visitor ID. If
// your app uses another ID for Pendo, look it up here.
//
// In Onyx:
// - Add the Pendo MCP server with the client credentials sign-in method, so
//   Onyx gets and renews the Pendo token itself.
// - In the agent editor, under Advanced Options > Tool Argument Overrides, set
//   the visitor ID argument of each Pendo tool that takes one to
//   {{header.X-Visitor-Id}}. The model then does not see the argument and
//   cannot look up another visitor, whatever the user asks.

import type { ChatContext, EndUser } from "../src/types.ts";

export { authenticate } from "./jwt-hooks.ts";

export async function getChatContext(user: EndUser): Promise<ChatContext> {
  return { requestHeaders: { "X-Visitor-Id": user.id } };
}
