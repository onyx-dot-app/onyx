export type IntegrationKind = "mcp" | "api";
export type IntegrationShape = "mcp_server" | "openapi" | "graphql";
export type AuthMode = "none" | "shared" | "individual";
export type AuthMethod =
  | "oauth2"
  | "api_key"
  | "onyx_login"
  | "managed"
  | "client_credentials";
export type ConnectionState =
  | "connected"
  | "not_connected"
  | "needs_reconnect"
  | "not_set_up";
/** From the least strict to the most strict. "auto": the Auto Approve Model
 * decides each call; a safe call runs, and each other call asks. */
export type PolicyValue = "allow" | "auto" | "ask" | "blocked";

export type LinkValue = "inherit" | PolicyValue;
/** The access of an integration: Off, Available (each member connects it)
 * or Required. */
export type InstallationPolicy = "REQUIRED" | "AVAILABLE" | "NOT_AVAILABLE";
export type McpTransport = "STREAMABLE_HTTP" | "SSE";
export type OAuthProviderMode = "manual" | "discovery";

export interface IntegrationStatus {
  state: ConnectionState;
  reason: string | null;
  /** Calls use the organization connection, also for a migrated custom app
   * in individual mode whose user saved no values. */
  uses_organization_connection?: boolean;
}

export interface CredentialField {
  key: string;
  label: string;
  secret: boolean;
}

/** What one user gets from an integration (`access.state`). Only an admin
 * can change "not_available"; the user can connect "not_connected". */
export type MemberIntegrationState =
  | "not_available"
  | "not_connected"
  | "connected";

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
  "removed_from_catalog",
  // Plugin needs.
  "not_supported",
  "product_off",
] as const;

export type IntegrationStateReason = (typeof INTEGRATION_STATE_REASONS)[number];

/** The access facts of one integration for the user who reads it. */
export interface IntegrationAccess {
  state: MemberIntegrationState;
  /** Why the state is not connected. A code this client does not know shows
   * `message`. */
  reason: IntegrationStateReason | null;
  /** The service's own words, when it gave some. */
  message: string | null;
  /** On for the user whatever the user's choice. */
  required: boolean;
  /** The install setting for the user, with the group settings. */
  installation_policy: InstallationPolicy;
  /** The saved on/off choice of the user. Null: the user made no choice. */
  user_choice: boolean | null;
  /** The choice under the install setting. */
  user_enabled: boolean;
  /** The user can change the integration and its actions. */
  can_manage: boolean;
}

export interface IntegrationAction {
  key: string;
  display_name: string;
  description: string | null;
  read_only: boolean | null;
  default_policy: PolicyValue;
  admin_policy: PolicyValue | null;
  effective_admin_policy: PolicyValue;
  /** The top-level argument names of the action's input schema, sorted. */
  argument_names: string[];
  /** A read-only action with no required argument, which an admin can run
   * as a test of the sign-in. */
  can_test?: boolean;
}

/** The result of `POST /admin/integrations/{id}/test`. */
export interface ConnectionTestResult {
  outcome: "passed" | "failed" | "not_connected" | "no_safe_call";
  status_code: number | null;
  /** The start of the answer, or the reason, when the test did not pass. */
  detail: string | null;
  action_count: number;
}

/** One integration in `GET /integrations/agent-catalog`. */
export interface AgentCatalogIntegration {
  id: number;
  name: string;
  description: string | null;
  kind: IntegrationKind;
  shape: IntegrationShape;
  users_can_save_always_allow: boolean;
  actions: IntegrationAction[];
}

export interface AdminIntegration {
  id: number;
  kind: IntegrationKind;
  shape: IntegrationShape;
  name: string;
  description: string | null;
  auth_mode: AuthMode;
  auth_method: AuthMethod | null;
  /** What the user who reads the row gets from the integration. */
  access: IntegrationAccess;
  created_by_email: string | null;
  action_count: number;
  /** The access for everyone. It applies once the setup is done. */
  state: IntegrationAvailability;
  /** What the setup needs; null when the setup is done. */
  setup_reason: IntegrationStateReason | null;
  message: string | null;
  organization_status: IntegrationStatus | null;
  can_manage: boolean;
  /** The key of the catalog entry that the integration was set up from, or
   * null for an integration that is not from the Onyx catalog. */
  catalog_key: string | null;
  /** False when the user cannot manage it, or when Onyx provides the app. */
  can_delete: boolean;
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

export type OAuthClientView = Omit<OAuthClientInput, "client_secret"> & {
  has_client_secret: boolean;
};

/** A full OpenAPI document (JSON or YAML text), or a base URL and endpoint
 * lines. With both, the lines edit the given document. */
export interface OpenApiConfigInput {
  shape: "openapi";
  openapi_document?: string | null;
  base_url?: string | null;
  endpoints?: string[] | null;
  /** `METHOD /path` of each operation to keep; null keeps each one. */
  operations?: string[] | null;
}

/** The sign-in that a spec's `securitySchemes` declare. */
export interface DetectedSignIn {
  auth_method: "api_key" | "oauth2";
  header_template: Record<string, string> | null;
  authorization_url: string | null;
  token_url: string | null;
  scopes: string[];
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
  /** Set on import only. `spec_url` is where Onyx found the spec. `title` is
   * the spec's `info.title`. */
  spec_url?: string | null;
  /** `METHOD /path` of each endpoint line, in the same order. */
  operation_keys?: string[];
  title?: string | null;
  description?: string | null;
  detected_sign_in?: DetectedSignIn | null;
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

/** One product of a catalog integration to change. A product left out keeps its
 * setting; on a create, its default. */
export interface CatalogProductInput {
  key: string;
  enabled?: boolean;
  /** Left out, the stored URL stays, or the catalog URL on a create. */
  url?: string;
}

/** An MCP server at its URL, or an integration from the Onyx catalog. */
export type McpServerConfigInput =
  | { shape: "mcp_server"; server_url: string; transport: McpTransport }
  | {
      shape: "mcp_server";
      catalog_key: string;
      products?: CatalogProductInput[];
    };

/** One product of a catalog integration: its MCP server. */
export interface CatalogProductView {
  key: string;
  name: string;
  url: string;
  enabled: boolean;
  /** False: the OAuth client in use cannot serve the product. */
  allowed: boolean;
  reason: IntegrationStateReason | null;
}

export interface McpServerConfigView {
  shape: "mcp_server";
  /** The server that a sign-in discovers OAuth from. */
  server_url: string;
  transport: McpTransport;
  sends_chat_file_ids: boolean;
  /** The key of the catalog entry, or null for a plain MCP server. */
  catalog_key: string | null;
  products: CatalogProductView[];
  /** The integration signs in with Onyx's own OAuth client. */
  uses_onyx_client: boolean;
}

export type IntegrationConfig =
  | McpServerConfigInput
  | OpenApiConfigInput
  | GraphQLConfig;

export type IntegrationConfigView =
  | McpServerConfigView
  | GraphQLConfig
  | OpenApiConfigView;

export interface AdminIntegrationDetail extends AdminIntegration {
  config: IntegrationConfigView;
  credential_fields: CredentialField[];
  header_template: Record<string, string> | null;
  users_can_save_always_allow: boolean;
  oauth_client: OAuthClientView | null;
  /** The groups with their own install setting. */
  group_settings: IntegrationGroupSetting[];
  /** The users that an admin gave the integration to, as Available. */
  user_grants: { user_id: string; email: string }[];
  /** What the caller may change of who gets the integration. */
  access_scope: IntegrationAccessScope;
  extra_server_urls: string[];
}

export interface IntegrationAccessScope {
  /** The company setting (Off, Available or Required). */
  can_set_company_access: boolean;
  /** Null: each group and each user. Else only these groups and the users
   * in them. */
  group_ids: number[] | null;
}

export interface IntegrationGroupSetting {
  group_id: number;
  group_name: string;
  state: IntegrationAvailability;
}

/** The access of an integration for everyone, or for one group: Off,
 * Available (each member connects it) or Required. */
export type IntegrationAvailability = "off" | "available" | "required";

/** One group to change. Null removes the setting of the group. */
export interface IntegrationGroupSettingChange {
  group_id: number;
  state: IntegrationAvailability | null;
}

export interface CatalogSetupStep {
  text: string;
  url: string | null;
}

/** One product of a catalog entry. */
export interface CatalogEntryProduct {
  key: string;
  name: string;
  url: string;
  default_on: boolean;
  /** False: the default client of this deployment cannot serve it. The
   * organization's own client can. */
  allowed: boolean;
  reason: IntegrationStateReason | null;
}

/** One entry of the Onyx integration catalog (`GET /integrations/catalog`).
 * An entry is a suggestion: an organization can set it up many times. */
export const CATALOG_CATEGORIES = [
  "productivity",
  "development",
  "communication",
  "sales",
] as const;
export type CatalogCategory = (typeof CATALOG_CATEGORIES)[number];

export interface CatalogEntry {
  key: string;
  name: string;
  description: string;
  /** The group of the entry on the catalog page. */
  category: CatalogCategory;
  /** The admin enters the client ID and secret of an OAuth app made in the
   * vendor's console. Otherwise the sign-in registers a client itself. */
  needs_oauth_client: boolean;
  /** Onyx's own client can sign in, so the client can be left out. */
  onyx_client_available: boolean;
  redirect_uri: string;
  setup_steps: CatalogSetupStep[];
  enable_command: string | null;
  /** The caller can set up the entry: for the organization (an action
   * manager), or as their own integration. */
  can_set_up: boolean;
  /** The caller can set up the entry as their own private integration, on
   * Customize. An entry that needs an OAuth app that an admin registers is
   * set up only for the organization, in Admin. */
  can_set_up_personally: boolean;
  products: CatalogEntryProduct[];
}

export interface IntegrationCreate {
  /** The company setting; Available when left out. A scoped manager's
   * integration starts Off. An integration that starts Off is given to its
   * creator, so Off is "Only me". */
  state?: IntegrationAvailability;
  name: string;
  description: string | null;
  auth_mode: AuthMode;
  auth_method: AuthMethod | null;
  credential_fields?: CredentialField[] | null;
  header_template: Record<string, string> | null;
  oauth_client: OAuthClientInput | null;
  config: IntegrationConfig;
  /** The fields of the organization connection, such as the API key of a
   * shared API key sign-in, saved with the integration. */
  organization_fields?: Record<string, string> | null;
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

export interface IntegrationActionsResponse {
  default_policy: PolicyValue | null;
  actions: IntegrationAction[];
}

export interface IntegrationActionsUpdate {
  /** Left out, the default row stays as it is. */
  default_policy?: PolicyValue | null;
  actions: Record<string, PolicyValue | null>;
}

/** A product of a catalog integration that is on. */
export interface MemberProductView {
  key: string;
  name: string;
}

export interface MemberIntegration {
  id: number;
  kind: IntegrationKind;
  shape: IntegrationShape;
  name: string;
  description: string | null;
  auth_mode: AuthMode;
  auth_method: AuthMethod | null;
  credential_fields: CredentialField[];
  status: IntegrationStatus;
  access: IntegrationAccess;
  users_can_save_always_allow: boolean;
  /** The user's saved credential values, masked. */
  credential_values: Record<string, string>;
  /** Null for a catalog integration, which has a server for each product. */
  server_url: string | null;
  /** The key of the catalog entry that the integration was set up from, or
   * null for an integration that is not from the Onyx catalog. */
  catalog_key: string | null;
  /** The products that are on. Empty for an integration that is not from the
   * Onyx catalog. */
  products: MemberProductView[];
  /** The user added this integration. */
  created_by_you: boolean;
  /** The user added it and it is Off, given to nobody else. */
  private_to_you: boolean;
  /** The user's installed plugins that need this integration. The user
   * disconnects it after uninstalling them. */
  used_by_plugins: string[];
}

export interface RequestedServer {
  name: string;
  url: string;
  transport: string | null;
  /** The catalog entry of the server, or null for a server that is not from
   * the Onyx catalog. */
  catalog_key: string | null;
  plugins: { id: string; name: string }[];
}

export interface MemberAction extends IntegrationAction {
  /** The user's own setting. `null` follows the admin. */
  user_policy: PolicyValue | null;
}

export interface MemberActionPolicies {
  users_can_save_always_allow: boolean;
  actions: MemberAction[];
}

export interface IntegrationOAuthCallbackResult {
  integration_id: number;
  return_path: string | null;
}

/** Who gets an integration (`PUT /admin/integrations/{id}/availability`). */
export interface IntegrationAvailabilityUpdate {
  state: IntegrationAvailability;
  group_settings?: IntegrationGroupSettingChange[];
  /** The users that get the integration as Available. Null keeps them. */
  user_ids?: string[] | null;
}
