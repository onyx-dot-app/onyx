import type { AuthConfigResponse } from "@onyx-ai/shared/api";
import {
  type AuthTypeMetadata,
  PlaygroundSignupNotice,
  SessionEndReason,
} from "@/lib/auth/types";
import {
  NEXT_PUBLIC_CLOUD_ENABLED,
  NEXT_PUBLIC_FORGOT_PASSWORD_ENABLED,
} from "@/lib/constants";
import { type ErrorResponseBody, FetchError } from "@/lib/fetcher";

export function authTypeMetadataFromResponse(
  data: AuthConfigResponse
): AuthTypeMetadata {
  return {
    multiTenant: NEXT_PUBLIC_CLOUD_ENABLED || data.multi_tenant,
    requiresVerification: data.requires_verification,
    anonymousUserEnabled: data.anonymous_user_enabled ?? null,
    passwordMinLength: data.password_min_length,
    passwordMaxLength: data.password_max_length,
    passwordRequireUppercase: data.password_require_uppercase,
    passwordRequireLowercase: data.password_require_lowercase,
    passwordRequireDigit: data.password_require_digit,
    passwordRequireSpecialChar: data.password_require_special_char,
    hasUsers: data.has_users,
    oauthEnabled: data.oauth_enabled,
    passwordAuthEnabled: data.password_auth_enabled,
    magicLinkEnabled: data.magic_link_enabled,
    emailConfigured: data.email_configured,
    isPlayground: data.is_playground,
    signupCodeRequired: data.signup_code_required,
    ssoProviders: data.sso_providers.map((provider) => ({
      name: provider.name,
      displayName: provider.display_name,
      providerType: provider.provider_type,
      authorizeUrl: provider.authorize_url,
    })),
    defaultLanguage: data.default_language ?? undefined,
  };
}

function isSessionEndReason(errorCode: string): errorCode is SessionEndReason {
  return Object.values(SessionEndReason).some((reason) => reason === errorCode);
}

export function sessionEndReasonFromErrorCode(
  errorCode: string | null | undefined
): SessionEndReason | null {
  return errorCode && isSessionEndReason(errorCode) ? errorCode : null;
}

export function isPlaygroundSignupNotice(
  code: string | null
): code is PlaygroundSignupNotice {
  return Object.values(PlaygroundSignupNotice).some(
    (notice) => notice === code
  );
}

/**
 * The `/auth/error` code for a sign-in request that failed, or null for the
 * page's general message. On the playground a gateway timeout means the
 * server is still building the workspace and emails the person when it is
 * ready. A lost connection proves nothing, so it keeps the general message.
 */
export function signInFailureCode(
  error: unknown,
  isPlayground: boolean
): string | null {
  if (!(error instanceof FetchError)) return null;
  if (isPlayground && error.status === 504) {
    return PlaygroundSignupNotice.STILL_BUILDING;
  }
  return error.message;
}

/** True when the server rejected the session itself, not only the request.
 * A plain 403 (e.g. missing permission) does not end the session. */
export function isSessionEndedResponse(
  status: number,
  body: ErrorResponseBody | null | undefined
): boolean {
  return (
    status === 403 && sessionEndReasonFromErrorCode(body?.error_code) !== null
  );
}

export function getAuthUrl(
  multiTenant: boolean,
  nextUrl: string | null
): string | null {
  const params = new URLSearchParams({ redirect: "true" });
  if (nextUrl) params.set("next", nextUrl);

  return multiTenant ? `/api/auth/oauth/authorize?${params}` : null;
}

export function passwordMeetsLengthRequirements(
  password: string,
  min: number,
  max: number
): boolean {
  return password.length >= min && password.length <= max;
}

export function passwordHasUppercase(password: string): boolean {
  return /[A-Z]/.test(password);
}

export function passwordHasLowercase(password: string): boolean {
  return /[a-z]/.test(password);
}

export function passwordHasDigit(password: string): boolean {
  return /\d/.test(password);
}

// Mirrors backend PASSWORD_SPECIAL_CHARS = "!@#$%^&*()_+-=[]{}|;:,.<>?"
export function passwordHasSpecialChar(password: string): boolean {
  return /[!@#$%^&*()_+\-=[\]{}|;:,.<>?]/.test(password);
}

/**
 * Validates a redirect URL to prevent Open Redirect vulnerabilities.
 * Only allows internal paths (relative URLs starting with /).
 *
 * Security: Rejects:
 * - External URLs (https://evil.com)
 * - Protocol-relative URLs (//evil.com)
 * - JavaScript URLs (javascript:alert(1))
 * - Data URLs (data:text/html,...)
 * - Absolute URLs with protocols
 */
export function validateInternalRedirect(
  url: string | null | undefined
): string | null {
  if (!url) {
    return null;
  }

  const trimmedUrl = url.trim();

  // The URL parser strips interior tab/CR/LF, so "/\t/evil.example" would slip
  // past the "//" check below and resolve to "//evil.example".
  for (let i = 0; i < trimmedUrl.length; i++) {
    const code = trimmedUrl.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) {
      return null;
    }
  }

  if (!trimmedUrl.startsWith("/")) {
    return null;
  }

  if (trimmedUrl.startsWith("//")) {
    return null;
  }

  // Rejects /javascript:alert(1), /http://evil.com, /data:text/html
  // but allows /chat?time=12:30:00, /admin#section:1
  if (trimmedUrl.match(/^[^?#]*:/)) {
    return null;
  }

  if (trimmedUrl.includes("\\")) {
    return null;
  }

  return trimmedUrl;
}

/** True when the login page should start SSO on load: single-tenant, password
 * login off, exactly one provider, and the `autoRedirectToSso` flag not off. */
export function shouldAutoStartSso(
  authTypeMetadata: AuthTypeMetadata | null,
  autoRedirectToSso: boolean
): boolean {
  if (!autoRedirectToSso || !authTypeMetadata) return false;
  return (
    !authTypeMetadata.multiTenant &&
    !authTypeMetadata.passwordAuthEnabled &&
    (authTypeMetadata.ssoProviders ?? []).length === 1
  );
}

// ---------------------------------------------------------------------------
// Stale SSO state restart
// ---------------------------------------------------------------------------

const STALE_SSO_STATE_ERRORS: ReadonlySet<string> = new Set([
  "ACCESS_TOKEN_DECODE_ERROR",
  "ACCESS_TOKEN_ALREADY_EXPIRED",
  "OAUTH_INVALID_STATE",
]);

const SSO_RESTART_STORAGE_KEY = "onyx:sso-restart";
// Covers one IdP round trip: a restart that fails again inside it shows the
// error, and a later stale link in the same tab restarts again.
const SSO_RESTART_WINDOW_MS = 5 * 60 * 1000;

export function isStaleSsoStateError(code: string | null): boolean {
  return code !== null && STALE_SSO_STATE_ERRORS.has(code);
}

/** Claims this tab's automatic SSO restart. False inside the window or when
 * storage throws, since an unrecorded restart could loop. */
export function claimSsoRestart(): boolean {
  try {
    const storage = window.sessionStorage;
    const now = Date.now();
    const lastRestart = Number(storage.getItem(SSO_RESTART_STORAGE_KEY));
    if (now - lastRestart < SSO_RESTART_WINDOW_MS) return false;
    storage.setItem(SSO_RESTART_STORAGE_KEY, String(now));
    return true;
  } catch {
    return false;
  }
}

/** The playground's sign-in card offers only Google and the email link, so it
 * shows on the multi-tenant playground with the link on. */
export function showsPlaygroundCard(
  authTypeMetadata: AuthTypeMetadata | null
): boolean {
  return (
    authTypeMetadata?.multiTenant === true &&
    authTypeMetadata.isPlayground &&
    authTypeMetadata.magicLinkEnabled
  );
}

/** A password reset arrives by email, so the sign-in page offers it only when
 * the backend can send one. */
export function showsForgotPassword(
  authTypeMetadata: AuthTypeMetadata | null | undefined
): boolean {
  return (
    NEXT_PUBLIC_FORGOT_PASSWORD_ENABLED &&
    authTypeMetadata?.emailConfigured === true
  );
}

interface SignupCodeNoticeInput {
  /** The page was opened from a sign-up link, now or earlier. */
  hasSignupCode: boolean;
  /** The address an invitation link names. */
  invitedEmail: string | null;
}

/** Cloud's sign-up page says that a new workspace needs a sign-up link. An
 * invited user needs no code, so an invitation link keeps the usual page. */
export function showsSignupCodeNotice(
  authTypeMetadata: AuthTypeMetadata | null,
  { hasSignupCode, invitedEmail }: SignupCodeNoticeInput
): boolean {
  return (
    authTypeMetadata?.multiTenant === true &&
    authTypeMetadata.signupCodeRequired &&
    !hasSignupCode &&
    !invitedEmail
  );
}
