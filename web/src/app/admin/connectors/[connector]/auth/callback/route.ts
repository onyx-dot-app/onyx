import { getDomain } from "@/lib/redirectSS";
import { buildUrl } from "@/lib/utilsSS";
import { NextRequest, NextResponse } from "next/server";
import { cookies } from "next/headers";
import { processCookies } from "@/lib/users/svcSS";
import { validateInternalRedirect } from "@/lib/auth/utils";
import {
  CONNECTOR_RETURN_PARAM,
  connectorReturnCookieName,
} from "@/lib/constants";

export const GET = async (
  request: NextRequest,
  { params }: { params: Promise<{ connector: string }> }
) => {
  const { connector } = await params;
  if (connector !== "gmail" && connector !== "google-drive") {
    return new NextResponse(null, { status: 404 });
  }
  const requestCookies = await cookies();

  const callbackEndpoint = `/manage/connector/${connector}/callback`;
  const url = new URL(buildUrl(callbackEndpoint));
  url.search = request.nextUrl.search;

  const response = await fetch(url.toString(), {
    headers: {
      cookie: processCookies(requestCookies),
    },
  });

  // The add page the sign-in started from goes back to this page once the
  // connector is added.
  const back = new URL(`/admin/connectors/${connector}`, getDomain(request));
  if (!response.ok) back.searchParams.set("message", "oauth_failed");
  const returnCookie = connectorReturnCookieName(connector);
  const returnTo = validateInternalRedirect(
    request.cookies.get(returnCookie)?.value
  );
  if (returnTo) back.searchParams.set(CONNECTOR_RETURN_PARAM, returnTo);

  const redirect = NextResponse.redirect(back);
  redirect.cookies.delete(returnCookie);
  return redirect;
};
