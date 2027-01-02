import type { AuthConfigResponse } from "@onyx-ai/shared/api";
import type { ErrorResponseBody } from "@/lib/fetcher";
import "server-only";

import { buildUrl, UrlBuilder } from "@/lib/utilsSS";
import { getDomain } from "@/lib/redirectSS";
import { NEXT_PUBLIC_CLOUD_ENABLED } from "@/lib/constants";
import { headers } from "next/headers";
import { NextRequest, NextResponse } from "next/server";
import { AuthTypeMetadata } from "@/lib/auth/types";
import { authTypeMetadataFromResponse } from "@/lib/auth/utils";
import { loginPath, ORIGINAL_PATH_HEADER } from "@/lib/auth/paths";
import { User } from "@/lib/types";
import { hasAnyAdminPermission } from "@/lib/permissions/utils";
import { getCurrentUserSS } from "@/lib/users/svcSS";

export async function getAuthTypeMetadataSS(): Promise<AuthTypeMetadata> {
  const res = await fetch(buildUrl("/auth/type"));
  if (!res.ok) {
    throw new Error("Failed to fetch data");
  }

  const data: AuthConfigResponse = await res.json();
  return authTypeMetadataFromResponse(data);
}

async function getGoogleOAuthUrlSS(
  nextUrl: string | null,
  startNewTeam: boolean
): Promise<string> {
  const url = UrlBuilder.fromClientUrl("/api/auth/oauth/authorize");
  if (nextUrl) url.addParam("next", nextUrl);
  if (startNewTeam) url.addParam("start_new_team", true);
  url.addParam("redirect", true);
  return url.toString();
}

export async function getAuthUrlSS(
  multiTenant: boolean,
  nextUrl: string | null,
  startNewTeam = false
): Promise<string> {
  return multiTenant ? getGoogleOAuthUrlSS(nextUrl, startNewTeam) : "";
}

async function logoutStandardSS(headers: Headers): Promise<Response> {
  return fetch(buildUrl("/auth/logout"), { method: "POST", headers });
}

export async function logoutSS(headers: Headers): Promise<Response | null> {
  return logoutStandardSS(headers);
}

export async function authErrorRedirect(
  request: NextRequest,
  response: Response,
  redirectStatus?: number
): Promise<NextResponse> {
  const errorUrl = new URL("/auth/error", getDomain(request));
  try {
    const body: ErrorResponseBody = await response.json();
    const detail = body?.detail;
    if (typeof detail === "string" && detail) {
      errorUrl.searchParams.set("error", detail);
    }
  } catch {}
  return NextResponse.redirect(errorUrl, redirectStatus);
}

interface AuthCheckResult {
  user: User | null;
  authTypeMetadata: AuthTypeMetadata | null;
  redirect?: string;
}

/** With `signedIn`, an anonymous user also goes to the login page: the page
 * holds what only a signed-in user has, such as settings or hosted pages. */
export async function requireAuth({
  signedIn = false,
}: { signedIn?: boolean } = {}): Promise<AuthCheckResult> {
  let user: User | null = null;
  let authTypeMetadata: AuthTypeMetadata | null = null;

  try {
    [authTypeMetadata, user] = await Promise.all([
      getAuthTypeMetadataSS(),
      getCurrentUserSS(),
    ]);
  } catch (e) {
    console.log(`Failed to fetch auth information - ${e}`);
  }

  if (!user || (signedIn && user.is_anonymous_user)) {
    const originalPath = (await headers()).get(ORIGINAL_PATH_HEADER);
    return {
      user,
      authTypeMetadata,
      redirect: loginPath({ next: originalPath }),
    };
  }

  if (user && !user.is_verified && authTypeMetadata?.requiresVerification) {
    return {
      user,
      authTypeMetadata,
      redirect: "/auth/waiting-on-verification",
    };
  }

  return { user, authTypeMetadata };
}

export async function requireAdminAuth(): Promise<AuthCheckResult> {
  const authResult = await requireAuth();

  if (authResult.redirect) {
    return authResult;
  }

  const { user, authTypeMetadata } = authResult;

  // Reaching the admin panel means holding some permission an admin route requires —
  // a scoped group manager may be a plain BASIC user, so a role check would bounce them.
  if (user && !hasAnyAdminPermission(user.admin_capabilities ?? [])) {
    return { user, authTypeMetadata, redirect: "/app" };
  }

  return authResult;
}
