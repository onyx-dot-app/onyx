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

export type MagicLinkRedeemed =
  | { state: "signed_in"; next_url: string; team_choice_token: null }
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
  magicLinkEnabled: boolean;
  ssoProviders?: SSOProviderOption[];
  defaultLanguage?: string;
}
