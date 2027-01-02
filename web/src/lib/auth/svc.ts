import type { AuthConfigResponse } from "@onyx-ai/shared/api";
import { AuthTypeMetadata, type MagicLinkRedeemed } from "@/lib/auth/types";
import { authTypeMetadataFromResponse } from "@/lib/auth/utils";
import { OAUTH_ATTEMPT_PARAM, OAUTH_CALLBACK_PATH } from "@/lib/auth/paths";
import {
  type ErrorResponseBody,
  FetchError,
  parseErrorDetail,
} from "@/lib/fetcher";

export async function fetchAuthTypeMetadata(
  url: string
): Promise<AuthTypeMetadata> {
  const res = await fetch(url);
  if (!res.ok) {
    console.error(`fetchAuthTypeMetadata: ${res.status} ${res.statusText}`);
    throw new Error("Failed to fetch auth type metadata");
  }
  const data: AuthConfigResponse = await res.json();
  return authTypeMetadataFromResponse(data);
}

export async function forgotPassword(email: string): Promise<void> {
  const response = await fetch(`/api/auth/forgot-password`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });

  if (!response.ok) {
    const error: ErrorResponseBody = await response.json().catch((e) => {
      console.warn("forgotPassword: failed to parse error response", e);
      return {};
    });
    const errorMessage =
      error?.detail || "An error occurred during password reset.";
    throw new Error(errorMessage);
  }
}

export async function resetPassword(
  token: string,
  password: string
): Promise<void> {
  const response = await fetch(`/api/auth/reset-password`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, password }),
  });

  if (!response.ok) {
    const error = await response.json().catch((e) => {
      console.warn("resetPassword: failed to parse error response", e);
      return {};
    });
    if (error?.detail?.code === "RESET_PASSWORD_INVALID_PASSWORD") {
      throw new Error(error.detail.reason || "Invalid password");
    }
    const errorMessage =
      error?.detail || "An error occurred during password reset.";
    throw new Error(errorMessage);
  }
}

export async function requestEmailVerification(email: string): Promise<void> {
  const response = await fetch("/api/auth/request-verify-token", {
    headers: { "Content-Type": "application/json" },
    method: "POST",
    body: JSON.stringify({ email }),
  });

  if (!response.ok) {
    const error: ErrorResponseBody = await response.json().catch((e) => {
      console.warn(
        "requestEmailVerification: failed to parse error response",
        e
      );
      return {};
    });
    throw new Error(error?.detail || "Failed to request email verification.");
  }
}

export async function verifyEmail(
  token: string,
  password: string
): Promise<void> {
  const response = await fetch("/api/auth/verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, password }),
  });

  if (!response.ok) {
    let detail = "";
    try {
      detail = (await response.json()).detail;
    } catch {}
    throw new Error(detail);
  }
}

export async function verifyCaptchaForOAuth(token: string): Promise<void> {
  const response = await fetch("/api/auth/captcha/oauth-verify", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });

  if (!response.ok) {
    const body: ErrorResponseBody = await response.json().catch((e) => {
      console.warn("verifyCaptchaForOAuth: failed to parse error response", e);
      return {};
    });
    throw new Error(
      `Captcha verify rejected: status=${response.status} detail=${body.detail ?? "(none)"}`
    );
  }
}

export async function impersonateUser(
  email: string,
  apiKey: string
): Promise<void> {
  const response = await fetch("/api/tenants/impersonate", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${apiKey}`,
    },
    body: JSON.stringify({ email }),
    credentials: "same-origin",
  });

  if (!response.ok) {
    const error: ErrorResponseBody = await response.json().catch((e) => {
      console.warn("impersonateUser: failed to parse error response", e);
      return {};
    });
    throw new Error(error?.detail || "Failed to impersonate user");
  }
}

export interface MagicLinkRequestOptions {
  /** Where to land after the link is redeemed. The backend keeps only same-site paths. */
  nextUrl?: string | null;
  /** Playground: the person chose "start a new team". */
  startNewTeam?: boolean;
}

/** Throws a `FetchError` whose message is the backend's `detail`, so the
 * caller can route on the error code. */
async function throwWithDetail(response: Response): Promise<never> {
  const detail = await parseErrorDetail(response, "Request failed");
  throw new FetchError(detail, response.status, { detail });
}

/**
 * Ask the backend to email a one-time sign-in link to `email`. Throws a
 * `FetchError` whose message is the backend's `detail`: a `MagicLinkRefusal`
 * code or a sentence.
 */
export async function requestMagicLink(
  email: string,
  { nextUrl = null, startNewTeam = false }: MagicLinkRequestOptions = {}
): Promise<void> {
  const response = await fetch("/api/auth/magic-link/request", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      email,
      next_url: nextUrl,
      start_new_team: startNewTeam,
    }),
  });
  if (!response.ok) await throwWithDetail(response);
}

/**
 * Redeem the token from an emailed link. The token works once. Pass `email`
 * when the backend asked for it (`confirm_email`). Throws a
 * `FetchError` whose message is the backend's `detail`: an error code such as
 * `MAGIC_LINK_INVALID` or a `PLAYGROUND_*` refusal, or a sentence.
 */
export async function redeemMagicLink(
  token: string,
  email?: string
): Promise<MagicLinkRedeemed> {
  const response = await fetch("/api/auth/magic-link/redeem", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(email === undefined ? { token } : { token, email }),
  });
  if (!response.ok) await throwWithDetail(response);
  return response.json();
}

/** Runs the Google callback from the browser and returns where to go next.
 * The answer sets the session cookie. */
export async function finishOAuthSignIn(attempt: string): Promise<string> {
  const query = new URLSearchParams({ [OAUTH_ATTEMPT_PARAM]: attempt });
  const response = await fetch(`${OAUTH_CALLBACK_PATH}?${query}`, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) await throwWithDetail(response);
  const answer: { location: string } = await response.json();
  return answer.location;
}
