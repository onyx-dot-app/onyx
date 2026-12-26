import "server-only";

import { authErrorUrl } from "@/app/auth/libSS";
import { appSignInRedirect, isAppSignInHandoff } from "@/lib/auth/appHandoff";
import { getDomain } from "@/lib/redirectSS";
import { SSO_SIGN_IN_TEST_PATH } from "@/lib/sso/utils";
import { buildUrl } from "@/lib/utilsSS";
import { NextRequest, NextResponse } from "next/server";

/** Where a finished SSO callback sends the browser, and the cookies it sets on the way. */
export interface SsoCallbackOutcome {
  location: string;
  /** Each Set-Cookie of the backend's answer, kept apart. */
  cookies: string[];
  /** The redirect status. Unset means Next's default. */
  status?: number;
}

/**
 * Runs the backend's SSO callback with the IdP's query and the browser's
 * cookies, and decides where the browser goes. A completed login arrives as a
 * 302 with the session cookie, a 401 is an unknown account, and a 4xx or 5xx
 * is a refusal.
 */
export async function finishSsoCallback(
  request: NextRequest,
  backendPath: string,
  search: string = request.nextUrl.search
): Promise<SsoCallbackOutcome> {
  const url = new URL(buildUrl(backendPath));
  url.search = search;
  const cookieHeader = request.headers.get("cookie") || "";
  const response = await fetch(url.toString(), {
    redirect: "manual",
    headers: cookieHeader ? { cookie: cookieHeader } : undefined,
  });
  const domain = getDomain(request);
  const cookies = response.headers.getSetCookie();

  if (response.status === 401) {
    return {
      location: new URL("/auth/create-account", domain).toString(),
      cookies: [],
    };
  }
  // Error responses carry the PKCE cleanup cookie, so it goes along.
  if (response.status >= 400) {
    return {
      location: (await authErrorUrl(request, response)).toString(),
      cookies,
    };
  }

  const location = response.headers.get("location");
  if (isAppSignInHandoff(location)) {
    return {
      location: appSignInRedirect(
        location,
        request.headers.get("user-agent"),
        domain
      ),
      cookies,
      status: 302,
    };
  }
  // An admin's sign-in test ends on its result page and makes no session,
  // so it has no cookie. The result is in the fragment.
  const target = new URL(location || "/", domain);
  if (target.pathname === SSO_SIGN_IN_TEST_PATH) {
    return {
      location: new URL(
        `${SSO_SIGN_IN_TEST_PATH}${target.hash}`,
        domain
      ).toString(),
      cookies,
      status: 302,
    };
  }
  if (cookies.length === 0) {
    return {
      location: (await authErrorUrl(request, response)).toString(),
      cookies: [],
    };
  }
  return { location: new URL(location || "/", domain).toString(), cookies };
}

function withCookies(response: NextResponse, cookies: string[]): NextResponse {
  // One header each: comma-joining would let one cookie's attributes (e.g.
  // the PKCE deletion's Max-Age=0) bleed into the session's.
  for (const cookie of cookies) {
    response.headers.append("set-cookie", cookie);
  }
  return response;
}

export function redirectToOutcome(outcome: SsoCallbackOutcome): NextResponse {
  return withCookies(
    NextResponse.redirect(outcome.location, outcome.status),
    outcome.cookies
  );
}

/** The outcome for a page that runs the callback from the browser. The
 * browser applies the cookies, then goes to `location` itself. */
export function jsonOutcome(outcome: SsoCallbackOutcome): NextResponse {
  return withCookies(
    NextResponse.json({ location: outcome.location }),
    outcome.cookies
  );
}
