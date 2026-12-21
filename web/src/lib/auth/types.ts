export enum SessionEndReason {
  EXPIRED = "SESSION_EXPIRED",
  TERMINATED = "SESSION_TERMINATED",
  UNRECOGNIZED = "SESSION_UNRECOGNIZED",
}

export enum MagicLinkRefusal {
  USE_SSO = "MAGIC_LINK_USE_SSO",
  INVALID = "MAGIC_LINK_INVALID",
  WRONG_EMAIL = "MAGIC_LINK_WRONG_EMAIL",
  PLAYGROUND_FREE_MAIL = "PLAYGROUND_FREE_MAIL",
}

/** Playground sign-up pages that say what happens next. They do not point to sales. */
export enum PlaygroundSignupNotice {
  // The request timed out at the gateway while the workspace was being
  // built. The server finishes it and emails the person.
  STILL_BUILDING = "PLAYGROUND_STILL_BUILDING",
  // Today's sign-ups reached the daily cap.
  SIGNUP_FULL = "PLAYGROUND_SIGNUP_FULL",
}

/** Cloud refused a new workspace: the sign-up had no valid sign-up code. */
export const CLOUD_SIGNUP_CODE_REQUIRED = "CLOUD_SIGNUP_CODE_REQUIRED";

export type MagicLinkRedeemed =
  | { state: "signed_in"; next_url: string; team_choice_token: null }
  // Playground: a team from the domain has a running trial. Redeeming
  // `team_choice_token` starts a new team; joining needs no call.
  | { state: "team_choice"; next_url: null; team_choice_token: string }
  // Opened in another browser than the one that asked for it. Redeem again
  // with the address the link went to; the token is still unused.
  | { state: "confirm_email"; next_url: null; team_choice_token: null };

export interface FastApiUsersErrorBody {
  detail?: string | { code: string; reason: string };
}

export type SSOProviderType = "GOOGLE_OAUTH" | "OIDC" | "SAML";

export interface SSOProviderOption {
  name: string;
  displayName: string;
  providerType: SSOProviderType;
  authorizeUrl: string;
}

export interface AuthTypeMetadata {
  multiTenant: boolean;
  requiresVerification: boolean;
  anonymousUserEnabled: boolean | null;
  passwordMinLength: number;
  passwordMaxLength: number;
  passwordRequireUppercase: boolean;
  passwordRequireLowercase: boolean;
  passwordRequireDigit: boolean;
  passwordRequireSpecialChar: boolean;
  hasUsers: boolean;
  oauthEnabled: boolean;
  passwordAuthEnabled: boolean;
  // "Get a link by email" is on, mail is configured and SSO is not the only
  // way in. On multi-tenant it takes the password form's place.
  magicLinkEnabled: boolean;
  emailConfigured: boolean;
  // The playground deployment: login shows the trial sign-in card.
  isPlayground: boolean;
  // Cloud: a new workspace needs the code from a sign-up link.
  signupCodeRequired: boolean;
  // Enabled DB-backed SSO providers, one login button each. Empty on cloud
  // and when no provider rows exist.
  ssoProviders?: SSOProviderOption[];
  // Workspace UI language for pages before sign-in. Absent on cloud.
  defaultLanguage?: string;
}
