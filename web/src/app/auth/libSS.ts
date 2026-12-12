import "server-only";

import { authErrorPath } from "@/lib/auth/paths";
import { getDomain } from "@/lib/redirectSS";
import type { ErrorResponseBody } from "@/lib/fetcher";
import { NextRequest, NextResponse } from "next/server";

/** The error page for a failed auth response, showing its `detail` when it has one. */
export async function authErrorUrl(
  request: NextRequest,
  response: Response
): Promise<URL> {
  let detail: string | null = null;
  try {
    const body: ErrorResponseBody | null = await response.json();
    if (typeof body?.detail === "string") detail = body.detail;
  } catch {}
  return new URL(authErrorPath(detail), getDomain(request));
}

export async function authErrorRedirect(
  request: NextRequest,
  response: Response,
  redirectStatus?: number
): Promise<NextResponse> {
  return NextResponse.redirect(
    await authErrorUrl(request, response),
    redirectStatus
  );
}
