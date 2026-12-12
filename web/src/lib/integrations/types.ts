import type {
  CatalogEntryProduct,
  CatalogIntegrationView,
  CatalogProductInput,
  CatalogProductView,
  CatalogSetupStep,
  IntegrationAccessScope,
  IntegrationAvailability,
  IntegrationAvailabilityUpdate,
  IntegrationGroupSettingChange,
  IntegrationGroupSettingView,
  IntegrationAccess,
  IntegrationOAuthProviderMode,
  IntegrationStateReason,
  IntegrationStatus,
  MemberIntegration,
  MemberIntegrationState,
  McpServerConfigInput,
  McpServerConfigView,
  MemberProductView,
  AdminIntegration,
  AdminIntegrationDetail,
  ConnectionState,
  CredentialField,
  IntegrationActionsResponse,
  IntegrationActionView,
  MemberAction,
  OAuthClientView,
  RequestedServer,
} from "@onyx-ai/shared/api";

export type {
  CatalogEntryProduct,
  CatalogIntegrationView,
  CatalogProductInput,
  CatalogProductView,
  CatalogSetupStep,
  IntegrationAccess,
  IntegrationAccessScope,
  IntegrationAvailability,
  IntegrationAvailabilityUpdate,
  IntegrationGroupSettingChange,
  IntegrationStateReason,
  IntegrationStatus,
  MemberIntegration,
  MemberIntegrationState,
  McpServerConfigInput,
  McpServerConfigView,
  MemberProductView,
  AdminIntegration,
  AdminIntegrationDetail,
  ConnectionState,
  CredentialField,
  IntegrationActionsResponse,
  IntegrationActionView,
  MemberAction,
  OAuthClientView,
  RequestedServer,
};
/** "onyx": Onyx's own client of a catalog entry, which takes no client ID or
 * secret. */
export type OAuthProviderMode = IntegrationOAuthProviderMode;
export type IntegrationGroupSetting = IntegrationGroupSettingView;

export type IntegrationKind = "mcp" | "api";
export type IntegrationShape =
  | "mcp_server"
  | "openapi"
  | "graphql"
  | "preset"
  | "custom";
export type AuthMode = "none" | "shared" | "individual";
export type AuthMethod =
  | "oauth2"
  | "api_key"
  | "onyx_login"
  | "managed"
  | "client_credentials";
/** From the least strict to the most strict. "auto": the Auto Approve Model
 * decides each call; a safe call runs, and each other call asks. */
export type PolicyValue = "allow" | "auto" | "ask" | "blocked";

export type LinkValue = "inherit" | PolicyValue;
/** The access of an integration: Off, Available (each member connects it)
 * or Required. */
export type InstallationPolicy = "REQUIRED" | "AVAILABLE" | "NOT_AVAILABLE";
export type McpTransport = "STREAMABLE_HTTP" | "SSE";
/** Why a member state, an admin state or a product is not fully usable. The
 * server computes it; the client only shows copy for it. */
export const INTEGRATION_STATE_REASONS = [
  // Member: not_available.
  "no_access",
  // Member not_available, and admin needs_setup.
  "not_set_up",
  "missing_client",
  "missing_header_template",
  "organization_not_connected",
  // Member: not_connected.
  "turned_off",
  "never_connected",
  "sign_in_expired",
  "sign_in_revoked",
  "sign_in_settings_changed",
  "needs_more_access",
  "onyx_login_unavailable",
  // Admin needs_setup, and products.
  "needs_own_client",
  "tools_not_loaded",
  // Plugin needs.
  "not_supported",
  "product_off",
] as const satisfies readonly IntegrationStateReason[];

/** One integration in `GET /integrations/agent-catalog`. */
export interface AgentCatalogIntegration {
  id: number;
  name: string;
  description: string | null;
  kind: IntegrationKind;
  shape: IntegrationShape;
  users_can_save_always_allow: boolean;
  actions: IntegrationActionView[];
}

export interface OAuthClientInput {
  provider_mode: OAuthProviderMode;
  authorization_url: string;
  token_url: string;
  scopes: string[] | null;
  additional_params: Record<string, string> | null;
  pkce: boolean | null;
  client_id: string | null;
  client_secret: string | null;
}

/** A full OpenAPI document (JSON or YAML text), or a base URL and endpoint
 * lines. With both, the lines edit the given document. */
export interface OpenApiConfigInput {
  shape: "openapi";
  openapi_document?: string | null;
  base_url?: string | null;
  endpoints?: string[] | null;
}

export interface OpenApiConfigView {
  shape: "openapi";
  openapi_document: string;
  base_url: string;
  /** One `METHOD /path?query Name` line per operation. */
  endpoints: string[];
  /** On import, one `METHOD /path: reason` line per operation that no tool
   * can call. The document leaves them out. */
  skipped: string[];
}

/** A GraphQL endpoint and its schema as SDL. */
export interface GraphQLConfig {
  shape: "graphql";
  endpoint_url: string;
  graphql_schema: string;
}

/** A server error for one endpoint line; `line` is its index. */
export interface EndpointLineError {
  line: number;
  message: string;
}

export type IntegrationConfig =
  | McpServerConfigInput
  | OpenApiConfigInput
  | GraphQLConfig
  | {
      shape: "preset";
      preset_id: string;
      organization_credentials: Record<string, string> | null;
    };

export type IntegrationConfigView =
  | McpServerConfigView
  | GraphQLConfig
  | OpenApiConfigView
  | { shape: "preset"; preset_id: string }
  | { shape: "custom"; upstream_url_patterns: string[] };

export interface IntegrationPreset {
  id: string;
  name: string;
  auth_methods: (AuthMethod | null)[];
  required_org_credential_fields: CredentialField[];
  setup_steps: string[];
  /** The vendor page where the admin creates the OAuth app. */
  setup_url: string | null;
  /** The redirect URI to register with the service. Null without OAuth. */
  callback_url: string | null;
  scopes: string[];
}

export interface IntegrationCreate {
  /** The company setting; Available when left out. A scoped manager's
   * integration starts Off, given to the manager. */
  state?: IntegrationAvailability;
  name: string;
  description: string | null;
  auth_mode: AuthMode;
  auth_method: AuthMethod | null;
  credential_fields?: CredentialField[] | null;
  header_template: Record<string, string> | null;
  oauth_client: OAuthClientInput | null;
  config: IntegrationConfig;
}

export interface IntegrationUpdate {
  name?: string;
  description?: string | null;
  auth_mode?: AuthMode;
  auth_method?: AuthMethod | null;
  credential_fields?: CredentialField[] | null;
  header_template?: Record<string, string> | null;
  users_can_save_always_allow?: boolean;
  oauth_client?: OAuthClientInput | null;
  config?: IntegrationConfig;
}

export interface IntegrationActionsUpdate {
  /** Left out, the default row stays as it is. */
  default_policy?: PolicyValue | null;
  /** By action id. */
  actions: Record<number, PolicyValue | null>;
}

export interface MemberActionPolicies {
  users_can_save_always_allow: boolean;
  actions: MemberAction[];
}

export interface IntegrationOAuthCallbackResult {
  integration_id: number;
  return_path: string | null;
}
