// Example hooks for an agent that uses Pendo's Agent Toolkit MCP server.
// Authentication is the same as in jwt-hooks.ts. Each chat also tells the
// agent the user's Pendo visitor ID, so the agent can look up what this user
// did in your app.
//
// Use it with PROXY_HOOKS_MODULE=./examples/pendo-hooks.ts and APP_JWT_SECRET.
// This example assumes that the JWT `sub` is the user's Pendo visitor ID. If
// your app uses another ID for Pendo, look it up here.
//
// In Onyx, add the Pendo MCP server with the client credentials sign-in
// method, so Onyx gets and renews the Pendo token itself. The proxy then
// sends no Pendo credentials.

import type { ChatContext, EndUser } from "../src/types.ts";

export { authenticate } from "./jwt-hooks.ts";

export async function getChatContext(user: EndUser): Promise<ChatContext> {
  return {
    additionalContext:
      `The signed-in user's Pendo visitor ID is "${user.id}". When the user ` +
      "asks about their own activity in the app or reports a problem, call " +
      "the Pendo getSessionActivity tool with this visitor ID. Never look up " +
      "any other visitor.",
  };
}
