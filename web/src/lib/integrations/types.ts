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
/** "onyx": Onyx's own client of a catalog entry, which takes no client ID or
 * secret. */
export type OAuthProviderMode = "preset" | "manual" | "discovery" | "onyx";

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
  /** The identity that every setting of the action uses. */
  id: number;
  /** The action's name; a label, not an identity. */
  key: string;
  /** False: no listing has confirmed the action lately. Chat does not offer
   * it, and its settings stay. */
  available: boolean;
  display_name: string;
  description: string | null;
  read_only: boolean | null;
  default_policy: PolicyValue;
  admin_policy: PolicyValue | null;
  effective_admin_policy: PolicyValue;
  /** Onyx asks before each call of this action, so Allow has no effect. */
  always_asks: boolean;
  /** The top-level argument names of the action's input schema, sorted. */
  argument_names: string[];
  /** The MCP server of an MCP tool; null for another action. */
  mcp_server_id: number | null;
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
  preset_id: string | null;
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
  /** The catalog entry whose products all servers of the integration are,
   * also when an admin added them by URL; null for another integration. */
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
  /** The server of the product, which its actions name in their
   * `mcp_server_id`. Null for a product that was never on. */
  mcp_server_id: number | null;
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
  /** The catalog entry whose products its servers are, or null for a
   * custom MCP server. */
  catalog_key: string | null;
  products: CatalogProductView[];
  /** The integration signs in with Onyx's own OAuth client. */
  uses_onyx_client: boolean;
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
export interface CatalogEntry {
  key: string;
  name: string;
  description: string;
  /** The admin enters the client ID and secret of an OAuth app made in the
   * vendor's console. Otherwise the sign-in registers a client itself. */
  needs_oauth_client: boolean;
  /** Onyx's own client can sign in, so the client can be left out. */
  onyx_client_available: boolean;
  redirect_uri: string;
  setup_steps: CatalogSetupStep[];
  enable_command: string | null;
  /** The caller can add integrations, so it can set up the entry. */
  can_set_up: boolean;
  products: CatalogEntryProduct[];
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

export interface IntegrationActionsResponse {
  default_policy: PolicyValue | null;
  actions: IntegrationAction[];
}

export interface IntegrationActionsUpdate {
  /** Left out, the default row stays as it is. */
  default_policy?: PolicyValue | null;
  /** By action id. */
  actions: Record<number, PolicyValue | null>;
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
  preset_id: string | null;
  auth_mode: AuthMode;
  auth_method: AuthMethod | null;
  credential_fields: CredentialField[];
  status: IntegrationStatus;
  access: IntegrationAccess;
  users_can_save_always_allow: boolean;
  /** The user's saved credential values, masked. */
  credential_values: Record<string, string>;
  external_app_id: number | null;
  service_urls: string[];
  /** Null for a catalog integration, which has a server for each product. */
  server_url: string | null;
  /** The catalog entry whose products all servers of the integration are,
   * also when an admin added them by URL; null for another integration. */
  catalog_key: string | null;
  /** The products that are on. Empty for an integration that is not from the
   * Onyx catalog. */
  products: MemberProductView[];
  /** The user added this integration. */
  created_by_you: boolean;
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
