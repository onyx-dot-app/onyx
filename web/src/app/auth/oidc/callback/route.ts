import { finishSsoCallback, redirectToOutcome } from "@/app/auth/ssoCallbackSS";
import { NextRequest } from "next/server";

export const GET = async (request: NextRequest) =>
  redirectToOutcome(await finishSsoCallback(request, "/auth/oidc/callback"));
