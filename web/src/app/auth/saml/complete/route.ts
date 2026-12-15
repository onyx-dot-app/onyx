import { authErrorRedirect } from "@/app/auth/libSS";
import { redirectToOutcome } from "@/app/auth/ssoCallbackSS";
import { getDomain } from "@/lib/redirectSS";
import { buildUrl } from "@/lib/utilsSS";
import { NextRequest } from "next/server";

export const GET = async (request: NextRequest) => {
  const url = new URL(buildUrl("/auth/saml/complete"));
  url.search = request.nextUrl.search;
  const cookieHeader = request.headers.get("cookie") || "";

  const response = await fetch(url.toString(), {
    redirect: "manual",
    headers: cookieHeader ? { cookie: cookieHeader } : undefined,
  });

  const location = response.headers.get("location");
  if (response.status !== 302 || !location) {
    return authErrorRedirect(request, response);
  }

  return redirectToOutcome({
    location: new URL(location, getDomain(request)).toString(),
    cookies: response.headers.getSetCookie(),
    status: 302,
  });
};
