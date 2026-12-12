import {
  finishSsoCallback,
  jsonOutcome,
  redirectToOutcome,
} from "@/app/auth/ssoCallbackSS";
import {
  authErrorPath,
  OAUTH_CALLBACK_PATH,
  OAUTH_FINISHING_PATH,
} from "@/lib/auth/paths";
import { getDomain } from "@/lib/redirectSS";
import { NextRequest, NextResponse } from "next/server";

// Carries Google's query from the redirect to the progress page's call, so
// the code and state never sit in a page URL that analytics can record.
const CALLBACK_QUERY_COOKIE = "onyx_oauth_callback_query";
const CALLBACK_QUERY_MAX_AGE_SECONDS = 5 * 60;

interface StatePayload {
  // A provider-row Google flow round-trips its row name; the env-credential
  // flow does not.
  provider_name?: unknown;
  // Set by the backend's authorize step for a playground browser sign-in
  // (onyx/auth/users.py:PROGRESS_PAGE_STATE_KEY).
  progress_page?: unknown;
}

// Read for routing only; the backend still verifies the signature.
function readStatePayload(search: string): StatePayload | null {
  const state = new URLSearchParams(search).get("state");
  if (!state) return null;
  try {
    return JSON.parse(
      Buffer.from(state.split(".")[1] ?? "", "base64url").toString("utf8")
    );
  } catch {
    return null;
  }
}

function backendPathFor(state: StatePayload | null): string {
  return typeof state?.provider_name === "string"
    ? "/auth/oidc/callback"
    : "/auth/oauth/callback";
}

function queryCookie(
  request: NextRequest,
  value: string,
  maxAgeSeconds: number
): string {
  const secure = getDomain(request).startsWith("https:") ? "; Secure" : "";
  return `${CALLBACK_QUERY_COOKIE}=${encodeURIComponent(value)}; Path=${OAUTH_CALLBACK_PATH}; Max-Age=${maxAgeSeconds}; HttpOnly; SameSite=Lax${secure}`;
}

/** The progress page's call: runs the callback with the stored query and
 * answers where to go next. */
async function finishForProgressPage(
  request: NextRequest
): Promise<NextResponse> {
  const search = request.cookies.get(CALLBACK_QUERY_COOKIE)?.value;
  const cleared = queryCookie(request, "", 0);
  if (!search) {
    return jsonOutcome({
      location: new URL(authErrorPath(), getDomain(request)).toString(),
      cookies: [cleared],
    });
  }
  try {
    const outcome = await finishSsoCallback(
      request,
      backendPathFor(readStatePayload(search)),
      search
    );
    return jsonOutcome({ ...outcome, cookies: [...outcome.cookies, cleared] });
  } catch (error) {
    // The backend did not answer; on the playground the build goes on.
    console.error("OAuth callback failed:", error);
    return NextResponse.json(
      { detail: "The sign-in did not finish in time." },
      { status: 504 }
    );
  }
}

/**
 * Wrapper around the FastAPI callback, which adds back a redirect to the main
 * app. Migrated provider rows allowlist this URL at the IdP, so their flows
 * land here too and are dispatched to the row callback.
 */
export const GET = async (request: NextRequest) => {
  if (request.headers.get("accept")?.includes("application/json")) {
    return finishForProgressPage(request);
  }

  const search = request.nextUrl.search;
  const state = readStatePayload(search);
  // On the playground the callback may build a new workspace, so the browser
  // waits on a page that shows progress.
  if (state?.progress_page === "true") {
    return redirectToOutcome({
      location: new URL(OAUTH_FINISHING_PATH, getDomain(request)).toString(),
      cookies: [queryCookie(request, search, CALLBACK_QUERY_MAX_AGE_SECONDS)],
    });
  }

  return redirectToOutcome(
    await finishSsoCallback(request, backendPathFor(state), search)
  );
};
