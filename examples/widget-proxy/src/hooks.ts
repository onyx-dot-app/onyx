// =============================================================================
// YOUR AUTH CODE HERE
//
// The proxy calls `authenticate` for every widget request. Until you replace
// it, it rejects every request, so the proxy cannot forward anything to Onyx
// with your API key.
//
// Typical implementations:
// - Verify a JWT that your app issues to signed-in users, and return its
//   subject.
// - Look up a session ID in your session store.
// - Call your identity provider's token introspection endpoint.
//
// Return null for any request you cannot positively identify.
// =============================================================================

import type { IncomingMessage } from "node:http";

import type { ChatContext, EndUser } from "./types.ts";

let hasWarned = false;

export async function authenticate(
  _request: IncomingMessage,
  _bearerToken: string | null
): Promise<EndUser | null> {
  if (!hasWarned) {
    console.warn(
      "widget-proxy: authenticate() in src/hooks.ts is not implemented, " +
        "so every request is rejected. Replace it with your auth code."
    );
    hasWarned = true;
  }
  return null;
}

// Optional: values to add to the user's chat requests. See ChatContext.
export async function getChatContext(_user: EndUser): Promise<ChatContext> {
  return {};
}
