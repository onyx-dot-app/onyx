import { getDomain } from "@/lib/redirectSS";
import { buildUrl } from "@/lib/utilsSS";
import { NextRequest, NextResponse } from "next/server";
import { cookies } from "next/headers";
import { processCookies } from "@/lib/users/svcSS";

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

  if (!response.ok) {
    return NextResponse.redirect(
      new URL(
        `/admin/connectors/${connector}?message=oauth_failed`,
        getDomain(request)
      )
    );
  }

  return NextResponse.redirect(
    new URL(`/admin/connectors/${connector}`, getDomain(request))
  );
};
