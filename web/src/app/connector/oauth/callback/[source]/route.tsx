import { INTERNAL_URL } from "@/lib/constants";
import { getDomain } from "@/lib/redirectSS";
import { NextRequest, NextResponse } from "next/server";
import type { ErrorResponseBody } from "@/lib/fetcher";
import { desktopOAuthReturnUrl, isDesktopOAuthState } from "@/lib/oauth/launch";

interface OAuthCallbackProxyBody extends ErrorResponseBody {
  redirect_url?: string;
}

export async function GET(request: NextRequest) {
  const state = request.nextUrl.searchParams.get("state");
  if (state && isDesktopOAuthState(state)) {
    const callback = new URL(
      request.nextUrl.pathname + request.nextUrl.search,
      getDomain(request)
    );
    return NextResponse.redirect(desktopOAuthReturnUrl(callback));
  }
  try {
    const backendUrl = new URL(INTERNAL_URL);
    backendUrl.pathname = request.nextUrl.pathname;
    backendUrl.search = request.nextUrl.search;

    const response = await fetch(backendUrl, {
      method: "GET",
      headers: request.headers,
      signal: request.signal,
    });

    const responseData: OAuthCallbackProxyBody = await response.json();
    if (responseData.redirect_url) {
      return NextResponse.redirect(responseData.redirect_url);
    }

    return new NextResponse(JSON.stringify(responseData), {
      status: response.status,
      headers: response.headers,
    });
  } catch (error: unknown) {
    console.error("Proxy error:", error);
    return NextResponse.json(
      {
        message: "Proxy error",
        error:
          error instanceof Error ? error.message : "An unknown error occurred",
      },
      { status: 500 }
    );
  }
}
