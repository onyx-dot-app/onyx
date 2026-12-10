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
export type InstallationPolicy =
  | "REQUIRED"
  | "DEFAULT"
  | "AVAILABLE"
  | "NOT_AVAILABLE";
export type McpTransport = "STREAMABLE_HTTP" | "SSE";
export type OAuthProviderMode = "preset" | "manual" | "discovery";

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

/** What one user gets from an integration (`access.state`). */
export type MemberIntegrationState =
  | "on"
  | "turn_on"
  | "sign_in"
  | "no_access"
  | "turned_off";

/** The access facts of one integration for the user who reads it. */
export interface IntegrationAccess {
  state: MemberIntegrationState;
  /** The install setting for the user, with the group settings. */
  installation_policy: InstallationPolicy;
  /** The saved on/off choice of the user. Null: the user made no choice. */
  user_choice: boolean | null;
  /** The choice under the install setting. */
  user_enabled: boolean;
  owner_email: string | null;
  is_owner: boolean;
  /** The user can change the integration, its shares and its actions. */
  can_manage: boolean;
  /** The company setting is above Not available, so each user has access. */
  shared_with_everyone: boolean;
}

/** The shares of a private integration. A share gives use only. */
export interface IntegrationSharesView {
  integration_id: number;
  user_shares: { user_id: string; email: string }[];
  group_shares: { group_id: number; group_name: string }[];
}

/** The new set of shares; a share left out is removed. */
export interface IntegrationSharesUpdate {
  user_ids: string[];
  group_ids: number[];
}

export interface IntegrationAction {
  key: string;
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
  enabled: boolean;
  auth_mode: AuthMode;
  auth_method: AuthMethod | null;
  /** The company install setting. */
  installation_policy: InstallationPolicy;
  /** What the user who reads the row gets from the integration. */
  access: IntegrationAccess;
  created_by_email: string | null;
  action_count: number;
  needs_setup: boolean;
  setup_reason: string | null;
  organization_status: IntegrationStatus | null;
  can_manage: boolean;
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

export type IntegrationConfig =
  | { shape: "mcp_server"; server_url: string; transport: McpTransport }
  | OpenApiConfigInput
  | GraphQLConfig
  | {
      shape: "preset";
      preset_id: string;
      organization_credentials: Record<string, string> | null;
    };

export type IntegrationConfigView =
  | Exclude<IntegrationConfig, { shape: "preset" } | { shape: "openapi" }>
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
  /** The groups with a share. A shared group cannot be Not available. */
  group_shares: { group_id: number; group_name: string }[];
  extra_server_urls: string[];
}

export interface IntegrationGroupSetting {
  group_id: number;
  group_name: string;
  installation_policy: InstallationPolicy;
}

/** One group to change. Null removes the setting of the group. */
export interface IntegrationGroupSettingChange {
  group_id: number;
  installation_policy: InstallationPolicy | null;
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

export interface IntegrationCreate {
  for_organization: boolean;
  installation_policy?: InstallationPolicy;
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
  enabled?: boolean;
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
  mcp_server_id: number | null;
  server_url: string | null;
}

export interface RequestedServer {
  name: string;
  url: string;
  transport: string | null;
  plugins: { id: string; name: string }[];
}

/** One action of an integration in one chat. */
export interface ChatActionPolicyView {
  key: string;
  display_name: string;
  description: string | null;
  /** The policy with no pick for this chat. */
  policy: PolicyValue;
  /** The pick saved for this chat; null follows `policy`. */
  chat_policy: PolicyValue | null;
  /** The policy that applies in this chat: the saved pick, limited as any
   * pick is. */
  effective_policy: PolicyValue;
  /** The values that the user can pick for this chat. */
  choices: PolicyValue[];
  /** "Approve for this chat" runs the action with no question; an Ask or
   * Auto pick does not end it. */
  approved_for_chat: boolean;
}

export interface ChatIntegrationActionPolicies {
  integration_id: number;
  name: string;
  actions: ChatActionPolicyView[];
}

export interface ChatActionPolicies {
  integrations: ChatIntegrationActionPolicies[];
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
