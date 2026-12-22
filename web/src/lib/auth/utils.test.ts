import type { AuthConfigResponse } from "@onyx-ai/shared/api";
import {
  authTypeMetadataFromResponse,
  isSessionEndedResponse,
  sessionEndReasonFromErrorCode,
  shouldAutoStartSso,
  showsPlaygroundCard,
  showsSignupCodeNotice,
  signInFailureCode,
} from "@/lib/auth/utils";
import { FetchError } from "@/lib/fetcher";
import {
  type AuthTypeMetadata,
  SessionEndReason,
  type SSOProviderOption,
} from "@/lib/auth/types";

function provider(name: string): SSOProviderOption {
  return {
    name,
    displayName: name,
    providerType: "OIDC",
    authorizeUrl: `/api/auth/oidc/${name}/authorize`,
  };
}

// Self-hosted deployment where SSO is the only way in.
function ssoOnlyMetadata(
  overrides: Partial<AuthTypeMetadata> = {}
): AuthTypeMetadata {
  return {
    multiTenant: false,
    requiresVerification: false,
    anonymousUserEnabled: false,
    passwordMinLength: 8,
    passwordMaxLength: 64,
    passwordRequireUppercase: false,
    passwordRequireLowercase: false,
    passwordRequireDigit: false,
    passwordRequireSpecialChar: false,
    hasUsers: true,
    oauthEnabled: false,
    passwordAuthEnabled: false,
    magicLinkEnabled: false,
    emailConfigured: false,
    isPlayground: false,
    signupCodeRequired: false,
    ssoProviders: [provider("okta")],
    ...overrides,
  };
}

describe("shouldAutoStartSso", () => {
  test("starts the flow when one provider is the only way in", () => {
    expect(shouldAutoStartSso(ssoOnlyMetadata(), true)).toBe(true);
  });

  test("keeps the button while password login is on", () => {
    expect(
      shouldAutoStartSso(ssoOnlyMetadata({ passwordAuthEnabled: true }), true)
    ).toBe(false);
  });

  test("keeps the buttons when the user has to pick a provider", () => {
    expect(
      shouldAutoStartSso(
        ssoOnlyMetadata({
          ssoProviders: [provider("okta"), provider("entra")],
        }),
        true
      )
    ).toBe(false);
  });

  test("never starts with no provider to start", () => {
    expect(
      shouldAutoStartSso(ssoOnlyMetadata({ ssoProviders: [] }), true)
    ).toBe(false);
    expect(
      shouldAutoStartSso(ssoOnlyMetadata({ ssoProviders: undefined }), true)
    ).toBe(false);
  });

  test("never starts on cloud, where the workspace is not known yet", () => {
    expect(
      shouldAutoStartSso(ssoOnlyMetadata({ multiTenant: true }), true)
    ).toBe(false);
  });

  test("honors the escape hatch", () => {
    expect(shouldAutoStartSso(ssoOnlyMetadata(), false)).toBe(false);
  });

  test("does nothing when the auth metadata failed to load", () => {
    expect(shouldAutoStartSso(null, true)).toBe(false);
  });
});

describe("session rejection", () => {
  test.each(Object.values(SessionEndReason))(
    "a 403 with %s ends the session",
    (errorCode) => {
      expect(sessionEndReasonFromErrorCode(errorCode)).toBe(errorCode);
      expect(isSessionEndedResponse(403, { error_code: errorCode })).toBe(true);
    }
  );

  test("a permission 403 does not end the session", () => {
    expect(isSessionEndedResponse(403, { error_code: "UNAUTHORIZED" })).toBe(
      false
    );
    expect(isSessionEndedResponse(403, {})).toBe(false);
    expect(isSessionEndedResponse(403, null)).toBe(false);
  });

  test("a session code on another status does not end the session", () => {
    expect(
      isSessionEndedResponse(401, {
        error_code: SessionEndReason.TERMINATED,
      })
    ).toBe(false);
  });

  test("other codes are not session end reasons", () => {
    expect(sessionEndReasonFromErrorCode(undefined)).toBeNull();
    expect(sessionEndReasonFromErrorCode("")).toBeNull();
    expect(sessionEndReasonFromErrorCode("UNAUTHORIZED")).toBeNull();
  });
});

describe("signInFailureCode", () => {
  const offline = new TypeError("offline");
  const timedOut = new FetchError("Request failed", 504, null);
  const refused = new FetchError("PLAYGROUND_EMAIL_USED", 403, {
    detail: "PLAYGROUND_EMAIL_USED",
  });
  const unavailable = new FetchError("Could not check.", 503, {
    detail: "Could not check.",
  });

  test("on the playground a gateway timeout is still building", () => {
    expect(signInFailureCode(timedOut, true)).toBe("PLAYGROUND_STILL_BUILDING");
  });

  test("a lost connection keeps the general message", () => {
    expect(signInFailureCode(offline, true)).toBeNull();
  });

  test("an answer from the backend keeps its own message", () => {
    expect(signInFailureCode(refused, true)).toBe("PLAYGROUND_EMAIL_USED");
    expect(signInFailureCode(unavailable, true)).toBe("Could not check.");
  });

  test("off the playground nothing promises an email", () => {
    expect(signInFailureCode(offline, false)).toBeNull();
    expect(signInFailureCode(timedOut, false)).toBe("Request failed");
  });
});

describe("showsPlaygroundCard", () => {
  const playground = { multiTenant: true, isPlayground: true };

  test("shows on the multi-tenant playground with the email link on", () => {
    expect(
      showsPlaygroundCard(
        ssoOnlyMetadata({ ...playground, magicLinkEnabled: true })
      )
    ).toBe(true);
  });

  test("keeps the usual page without the link, off the playground, or without metadata", () => {
    expect(showsPlaygroundCard(ssoOnlyMetadata(playground))).toBe(false);
    expect(
      showsPlaygroundCard(
        ssoOnlyMetadata({ multiTenant: true, magicLinkEnabled: true })
      )
    ).toBe(false);
    expect(showsPlaygroundCard(null)).toBe(false);
  });
});

describe("showsSignupCodeNotice", () => {
  const gated = ssoOnlyMetadata({
    multiTenant: true,
    signupCodeRequired: true,
  });
  const noLink = { hasSignupCode: false, invitedEmail: null };

  test("shows on Cloud when a code is required and the page has none", () => {
    expect(showsSignupCodeNotice(gated, noLink)).toBe(true);
  });

  test("stays off for a sign-up link and for an invitation link", () => {
    expect(
      showsSignupCodeNotice(gated, { ...noLink, hasSignupCode: true })
    ).toBe(false);
    expect(
      showsSignupCodeNotice(gated, {
        ...noLink,
        invitedEmail: "invited@example.com",
      })
    ).toBe(false);
  });

  test("stays off when sign-up is open, when self-hosted, or without metadata", () => {
    expect(
      showsSignupCodeNotice(ssoOnlyMetadata({ multiTenant: true }), noLink)
    ).toBe(false);
    expect(
      showsSignupCodeNotice(
        ssoOnlyMetadata({ multiTenant: false, signupCodeRequired: true }),
        noLink
      )
    ).toBe(false);
    expect(showsSignupCodeNotice(null, noLink)).toBe(false);
  });
});

describe("authTypeMetadataFromResponse", () => {
  it("maps the /auth/type response, with the SSO providers and the language", () => {
    const response: AuthConfigResponse = {
      multi_tenant: false,
      requires_verification: true,
      password_min_length: 8,
      password_max_length: 64,
      password_require_uppercase: true,
      password_require_lowercase: false,
      password_require_digit: true,
      password_require_special_char: false,
      has_users: true,
      oauth_enabled: false,
      password_auth_enabled: true,
      magic_link_enabled: false,
      email_configured: true,
      is_playground: false,
      signup_code_required: false,
      sso_providers: [
        {
          name: "okta",
          display_name: "Okta",
          provider_type: "OIDC",
          authorize_url: "/api/auth/oidc/okta/authorize",
          native_app_sso: false,
        },
      ],
      auth_cookie_name: "fastapiusersauth",
      default_language: "fr",
    };

    expect(authTypeMetadataFromResponse(response)).toEqual({
      multiTenant: false,
      requiresVerification: true,
      anonymousUserEnabled: null,
      passwordMinLength: 8,
      passwordMaxLength: 64,
      passwordRequireUppercase: true,
      passwordRequireLowercase: false,
      passwordRequireDigit: true,
      passwordRequireSpecialChar: false,
      hasUsers: true,
      oauthEnabled: false,
      passwordAuthEnabled: true,
      magicLinkEnabled: false,
      emailConfigured: true,
      isPlayground: false,
      signupCodeRequired: false,
      ssoProviders: [
        {
          name: "okta",
          displayName: "Okta",
          providerType: "OIDC",
          authorizeUrl: "/api/auth/oidc/okta/authorize",
        },
      ],
      defaultLanguage: "fr",
    });
  });
});
