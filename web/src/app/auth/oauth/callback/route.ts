import { authErrorRedirect } from "@/app/auth/libSS";
import { getDomain } from "@/lib/redirectSS";
import { buildUrl } from "@/lib/utilsSS";
import { NextRequest, NextResponse } from "next/server";
import { appSignInRedirect, isAppSignInHandoff } from "@/lib/auth/appHandoff";

function isProviderRowState(state: string | null): boolean {
  if (!state) return false;
  try {
    const payload = JSON.parse(
      Buffer.from(state.split(".")[1] ?? "", "base64url").toString("utf8")
    );
    return typeof payload.provider_name === "string";
  } catch {
    return false;
  }
}

export const GET = async (request: NextRequest) => {
  const rowFlow = isProviderRowState(request.nextUrl.searchParams.get("state"));
  const url = new URL(
    buildUrl(rowFlow ? "/auth/oidc/callback" : "/auth/oauth/callback")
  );
  url.search = request.nextUrl.search;
  const cookieHeader = request.headers.get("cookie") || "";

  const response = await fetch(url.toString(), {
    redirect: "manual",
    headers: cookieHeader ? { cookie: cookieHeader } : undefined,
  });
  if (response.status === 401) {
    return NextResponse.redirect(
      new URL("/auth/create-account", getDomain(request))
    );
  }

  // A completed login arrives as a 302, so 4xx/5xx is the failure signal here.
  // Error responses carry the PKCE cleanup cookie, so forward it too.
  if (response.status >= 400) {
    const errorRedirect = await authErrorRedirect(request, response);
    for (const cookie of response.headers.getSetCookie()) {
      errorRedirect.headers.append("set-cookie", cookie);
    }
    return errorRedirect;
  }

  const location = response.headers.get("location");
  if (isAppSignInHandoff(location)) {
    const handoff = NextResponse.redirect(
      appSignInRedirect(
        location,
        request.headers.get("user-agent"),
        getDomain(request)
      ),
      302
    );
    for (const cookie of response.headers.getSetCookie()) {
      handoff.headers.append("set-cookie", cookie);
    }
    return handoff;
  }

  const setCookieHeaders = response.headers.getSetCookie();
  if (setCookieHeaders.length === 0) {
    return authErrorRedirect(request, response);
  }

  const redirectUrl = response.headers.get("location") || "/";

  const redirectResponse = NextResponse.redirect(
    new URL(redirectUrl, getDomain(request))
  );

  for (const cookie of setCookieHeaders) {
    redirectResponse.headers.append("set-cookie", cookie);
  }
  return redirectResponse;
};
