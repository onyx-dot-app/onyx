import {
  finishSsoCallback,
  jsonOutcome,
  redirectToOutcome,
} from "@/app/auth/ssoCallbackSS";
import {
  authErrorPath,
  OAUTH_ATTEMPT_PARAM,
  OAUTH_CALLBACK_PATH,
  OAUTH_FINISHING_PATH,
} from "@/lib/auth/paths";
import { getDomain } from "@/lib/redirectSS";
import { NextRequest, NextResponse } from "next/server";

// Carries Google's query from the redirect to the progress page's call, so
// the code and state never sit in a page URL that analytics can record. One
// cookie per sign-in attempt, so two tabs do not clear each other's.
const QUERY_COOKIE_PREFIX = "onyx_oauth_query_";
const QUERY_COOKIE_MAX_AGE_SECONDS = 5 * 60;
// Browsers drop a cookie over 4096 bytes; a longer query skips the progress
// page instead.
const MAX_QUERY_COOKIE_VALUE_LENGTH = 3500;
const ATTEMPT_ID = /^[0-9a-f-]{36}$/;
// The backend stopped answering mid-request (undici's own timeouts). Any other
// failure means the request did not get through.
const TIMEOUT_CODES = new Set([
  "UND_ERR_HEADERS_TIMEOUT",
  "UND_ERR_BODY_TIMEOUT",
]);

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
  attempt: string,
  value: string,
  maxAgeSeconds: number
): string {
  const secure = getDomain(request).startsWith("https:") ? "; Secure" : "";
  return `${QUERY_COOKIE_PREFIX}${attempt}=${value}; Path=${OAUTH_CALLBACK_PATH}; Max-Age=${maxAgeSeconds}; HttpOnly; SameSite=Lax${secure}`;
}

function isTimeout(error: unknown): boolean {
  const cause = error instanceof Error ? error.cause : undefined;
  const code =
    typeof cause === "object" && cause !== null && "code" in cause
      ? cause.code
      : undefined;
  return typeof code === "string" && TIMEOUT_CODES.has(code);
}

/** The progress page's call: runs the callback with its attempt's stored
 * query and answers where to go next. */
async function finishForProgressPage(
  request: NextRequest
): Promise<NextResponse> {
  const attempt = request.nextUrl.searchParams.get(OAUTH_ATTEMPT_PARAM) ?? "";
  const search = ATTEMPT_ID.test(attempt)
    ? request.cookies.get(`${QUERY_COOKIE_PREFIX}${attempt}`)?.value
    : undefined;
  if (!search) {
    return jsonOutcome({
      location: new URL(authErrorPath(), getDomain(request)).toString(),
      cookies: [],
    });
  }
  const cleared = queryCookie(request, attempt, "", 0);
  try {
    const outcome = await finishSsoCallback(
      request,
      backendPathFor(readStatePayload(search)),
      search
    );
    return jsonOutcome({ ...outcome, cookies: [...outcome.cookies, cleared] });
  } catch (error) {
    console.error("OAuth callback failed:", error);
    // On the playground a timeout means the build goes on; the web says so.
    return NextResponse.json(
      { detail: "The sign-in did not finish." },
      { status: isTimeout(error) ? 504 : 502 }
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
  const storedQuery = encodeURIComponent(search);
  // On the playground the callback may build a new workspace, so the browser
  // waits on a page that shows progress.
  if (
    state?.progress_page === "true" &&
    storedQuery.length <= MAX_QUERY_COOKIE_VALUE_LENGTH
  ) {
    const attempt = crypto.randomUUID();
    const page = new URL(OAUTH_FINISHING_PATH, getDomain(request));
    page.searchParams.set(OAUTH_ATTEMPT_PARAM, attempt);
    return redirectToOutcome({
      location: page.toString(),
      cookies: [
        queryCookie(
          request,
          attempt,
          storedQuery,
          QUERY_COOKIE_MAX_AGE_SECONDS
        ),
      ],
    });
  }

  return redirectToOutcome(
    await finishSsoCallback(request, backendPathFor(state), search)
  );
};
