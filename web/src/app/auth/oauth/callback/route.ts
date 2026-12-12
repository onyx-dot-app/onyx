import {
  finishSsoCallback,
  jsonOutcome,
  redirectToOutcome,
} from "@/app/auth/ssoCallbackSS";
import { OAUTH_FINISHING_PATH } from "@/lib/auth/paths";
import { getDomain } from "@/lib/redirectSS";
import { NextRequest, NextResponse } from "next/server";

interface StatePayload {
  // A provider-row Google flow round-trips its row name; the env-credential
  // flow does not.
  provider_name?: unknown;
  // Set by the backend's authorize step for a playground browser sign-in
  // (onyx/auth/users.py:PROGRESS_PAGE_STATE_KEY).
  progress_page?: unknown;
}

// Read for routing only; the backend still verifies the signature.
function readStatePayload(state: string | null): StatePayload | null {
  if (!state) return null;
  try {
    return JSON.parse(
      Buffer.from(state.split(".")[1] ?? "", "base64url").toString("utf8")
    );
  } catch {
    return null;
  }
}

/**
 * Wrapper around the FastAPI callback, which adds back a redirect to the main
 * app. Migrated provider rows allowlist this URL at the IdP, so their flows
 * land here too and are dispatched to the row callback.
 */
export const GET = async (request: NextRequest) => {
  const state = readStatePayload(request.nextUrl.searchParams.get("state"));
  const backendPath =
    typeof state?.provider_name === "string"
      ? "/auth/oidc/callback"
      : "/auth/oauth/callback";

  // The progress page calls back for JSON.
  if (request.headers.get("accept")?.includes("application/json")) {
    try {
      return jsonOutcome(await finishSsoCallback(request, backendPath));
    } catch (error) {
      console.error("OAuth callback failed:", error);
      return NextResponse.json(
        { detail: "The sign-in did not finish in time." },
        { status: 504 }
      );
    }
  }

  // On the playground the callback may build a new workspace, so the browser
  // waits on a page that shows progress.
  if (state?.progress_page === "true") {
    return NextResponse.redirect(
      new URL(
        `${OAUTH_FINISHING_PATH}${request.nextUrl.search}`,
        getDomain(request)
      )
    );
  }

  return redirectToOutcome(await finishSsoCallback(request, backendPath));
};
