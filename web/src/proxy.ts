import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { SERVER_SIDE_ONLY__AUTH_COOKIE_NAME } from "@/lib/constants";
import {
  isAuthPath,
  loginPath,
  ORIGINAL_PATH_HEADER,
  SIGNUP_CODE_COOKIE_NAME,
  SIGNUP_CODE_PARAM,
} from "@/lib/auth/paths";
import { artifactLinkHref } from "@/lib/library/artifactRedirect";
import {
  DESKTOP_HANDOFF_PATH,
  isDesktopOAuthCallback,
} from "@/lib/oauth/desktopCallback";

// Route prefixes that never allow anonymous access, so we fast-fail at the edge
// when no auth cookie is present. "/app" is intentionally excluded: it allows
// anonymous access via a runtime (Redis-backed) setting the edge can't read from
// cookies, so it's gated server-side by requireAuth() in
// web/src/app/app/layout.tsx instead.
const PROTECTED_ROUTES = ["/admin", "/agents", "/connector"];

const PUBLIC_ROUTES = ["/auth", "/anonymous", "/_next", "/api"];

// The CSP is emitted here, not in next.config.js `headers()` (which is baked
// into the build), so WEB_FRAME_PROTECTION_ENABLED is read at runtime and
// applies on restart without a rebuild.
//
// frame-ancestors controls who may embed Onyx in an <iframe>. On by default;
// WEB_FRAME_PROTECTION_ENABLED=false drops it so any origin may frame Onyx.
// chrome-extension:/moz-extension: are app-wide (the extension iframes every
// route, not just /nrf) and cover both Chromium and Firefox builds.
// X-Frame-Options is omitted: it can't express the extension allowance and
// modern browsers honor frame-ancestors.
const frameProtectionEnabled =
  process.env.WEB_FRAME_PROTECTION_ENABLED?.toLowerCase() !== "false";

// Strict CSP (default-src/script-src/connect-src/etc. directives). Off by
// default while the allowlist is validated against real deployments; enable
// with WEB_STRICT_CSP_ENABLED=true (runtime, no rebuild needed).
const strictCspEnabled =
  process.env.WEB_STRICT_CSP_ENABLED?.toLowerCase() === "true";

// Sentry has no tunnel configured, so the browser SDK POSTs events straight to
// the host embedded in the DSN. Derive that origin (build-inlined like the SDK
// itself) so connect-src covers both SaaS (*.ingest.*.sentry.io) and
// self-hosted instances; empty when Sentry is disabled or the DSN is unparseable.
const sentryConnectSrc = (() => {
  const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN;
  if (!dsn) return "";
  try {
    return new URL(dsn).origin;
  } catch {
    return "";
  }
})();

// NEXT_PUBLIC_* and NODE_ENV are inlined at build, so this stays build-time —
// only the frame-ancestors flag above is runtime.
const upgradeInsecureRequests =
  process.env.NEXT_PUBLIC_CLOUD_ENABLED === "true" &&
  process.env.NODE_ENV !== "development";

const CSP_HEADER = [
  "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com;",
  "font-src 'self' https://fonts.gstatic.com;",
  "object-src 'none';",
  "base-uri 'self';",
  "form-action 'self';",
  frameProtectionEnabled
    ? "frame-ancestors 'self' chrome-extension: moz-extension:;"
    : "",
  upgradeInsecureRequests ? "upgrade-insecure-requests;" : "",
  // 'unsafe-inline' is required: the App Router emits inline scripts for
  // hydration (nonce-based CSP is a deferred follow-up). PostHog is proxied
  // same-origin via /ph_ingest (next.config.js rewrites), so 'self' covers it.
  // googletagmanager.com lets the optional GTM bootstrap (NEXT_PUBLIC_GTM_ENABLED)
  // load gtm.js; GTM-configured downstream tags may need extra origins added.
  strictCspEnabled ? "default-src 'self';" : "",
  // app.cal.com serves the playground's Talk to sales booking embed.
  strictCspEnabled
    ? "script-src 'self' 'unsafe-inline' https://www.googletagmanager.com https://app.cal.com;"
    : "",
  strictCspEnabled
    ? `connect-src 'self'${sentryConnectSrc ? ` ${sentryConnectSrc}` : ""};`
    : "",
  strictCspEnabled ? "img-src 'self' data: blob: https:;" : "",
  strictCspEnabled ? "media-src 'self' blob: data:;" : "",
  strictCspEnabled ? "worker-src 'self' blob:;" : "",
  strictCspEnabled
    ? "frame-src 'self' https://app.cal.com https://cal.com;"
    : "",
]
  .filter(Boolean)
  .join(" ");

// Match every route except Next.js internals and static assets so the CSP rides
// on all document responses. The auth/EE logic below is pathname-gated, so the
// broader match doesn't change its behavior. Matchers must be static strings —
// no JS runs before `config` is read.
export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};

// Enterprise Edition specific routes (ONLY these get /ee rewriting)
const EE_ROUTES = [
  "/admin/groups",
  "/admin/performance/usage",
  "/admin/spending-limits",
  "/admin/performance/analytics",
  "/admin/performance/query-history",
  "/admin/theme",
  "/admin/performance/custom-analytics",
  "/admin/standard-answer",
  "/admin/export-logs",
  "/admin/service-status",
  "/admin/scim",
  "/admin/service-accounts",
  "/agents/stats",
];

// Long enough to open a sign-up link today and finish the sign-up later.
const SIGNUP_CODE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60;

function withSecurityHeaders(response: NextResponse): NextResponse {
  response.headers.set("Content-Security-Policy", CSP_HEADER);
  return response;
}

export async function proxy(request: NextRequest) {
  const pathname = request.nextUrl.pathname;
  const pathWithQuery = pathname + request.nextUrl.search;

  // Set, not merged, so a client cannot supply its own.
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set(ORIGINAL_PATH_HEADER, pathWithQuery);

  // A desktop-started OAuth callback goes back to the app, which holds the
  // session. Serve the handoff page ahead of any auth gate; the URL stays the
  // same, so the page builds the onyx:// link from it.
  if (
    isDesktopOAuthCallback(pathname, request.nextUrl.searchParams.get("state"))
  ) {
    return withSecurityHeaders(
      NextResponse.rewrite(new URL(DESKTOP_HANDOFF_PATH, request.url))
    );
  }

  const isProtectedRoute = PROTECTED_ROUTES.some((route) =>
    pathname.startsWith(route)
  );
  const isPublicRoute = PUBLIC_ROUTES.some((route) =>
    pathname.startsWith(route)
  );

  if (isProtectedRoute && !isPublicRoute) {
    const authCookie = request.cookies.get(SERVER_SIDE_ONLY__AUTH_COOKIE_NAME);

    // Require a real auth cookie; the anonymous-user cookie must not satisfy the
    // edge gate for these routes (the server-side role checks reject it anyway).
    if (!authCookie) {
      const loginUrl = new URL(loginPath({ next: pathWithQuery }), request.url);
      return withSecurityHeaders(NextResponse.redirect(loginUrl));
    }
  }

  if (EE_ROUTES.some((route) => pathname.startsWith(route))) {
    const newUrl = new URL(`/ee${pathname}`, request.url);
    return withSecurityHeaders(
      NextResponse.rewrite(newUrl, { request: { headers: requestHeaders } })
    );
  }

  // A page redirect under the /app loading boundary streams as a 200, so the
  // redirect of artifact links happens here.
  const artifactHref = await artifactLinkHref(request);
  if (artifactHref) {
    return withSecurityHeaders(
      NextResponse.redirect(new URL(artifactHref, request.url))
    );
  }

  const response = NextResponse.next({ request: { headers: requestHeaders } });

  // A Cloud sign-up link. Set here, not by the page, so the cookie is there
  // before the person can start a sign-up. Lax: it must come back with the
  // IdP's redirect.
  const signupCode = request.nextUrl.searchParams.get(SIGNUP_CODE_PARAM);
  if (signupCode && isAuthPath(pathname)) {
    response.cookies.set(SIGNUP_CODE_COOKIE_NAME, signupCode, {
      path: "/",
      httpOnly: true,
      sameSite: "lax",
      secure: process.env.NODE_ENV === "production",
      maxAge: SIGNUP_CODE_MAX_AGE_SECONDS,
    });
  }

  return withSecurityHeaders(response);
}
