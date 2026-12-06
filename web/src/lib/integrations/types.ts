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
export type PolicyValue = "allow" | "ask" | "blocked";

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

export interface McpResource {
  uri: string;
  name: string;
  title: string | null;
  description: string | null;
  mime_type: string | null;
  size: number | null;
}

export interface McpResourceTemplate {
  uri_template: string;
  name: string;
  title: string | null;
  description: string | null;
  mime_type: string | null;
  /** The template's variables, in order: what the user fills in. */
  variables: McpTemplateVariable[];
}

export interface McpTemplateVariable {
  name: string;
  /** A query variable (`{?page}`) can be left out; a path variable cannot. */
  required: boolean;
}

export interface McpPromptArgument {
  name: string;
  title: string | null;
  description: string | null;
  required: boolean;
}

export interface McpPrompt {
  name: string;
  title: string | null;
  description: string | null;
  arguments: McpPromptArgument[];
}

/** What the user can add to a chat from one MCP server. */
export interface McpContext {
  integration_id: number;
  integration_name: string;
  resources: McpResource[];
  resource_templates: McpResourceTemplate[];
  prompts: McpPrompt[];
  /** Whether the server suggests argument values. */
  completions: boolean;
  /** The protocol version that the session agreed on. */
  protocol_version: string | null;
}

export interface McpResourceContent {
  uri: string;
  mime_type: string | null;
  file_name: string;
  text: string | null;
  /** Base64. */
  blob: string | null;
}

export interface McpResourceRead {
  integration_id: number;
  integration_name: string;
  uri: string;
  contents: McpResourceContent[];
}

export interface McpPromptMessage {
  role: "user" | "assistant";
  type: "text" | "file" | "resource_link";
  text: string | null;
  /** Base64. */
  data: string | null;
  uri: string | null;
  name: string | null;
  mime_type: string | null;
  file_name: string | null;
}

export interface McpPromptResult {
  integration_id: number;
  integration_name: string;
  description: string | null;
  messages: McpPromptMessage[];
}

export type McpResourceReadRequest =
  | { persona_id: number; uri: string }
  | {
      persona_id: number;
      uri_template: string;
      arguments: Record<string, string>;
    };

export interface McpPromptRequest {
  persona_id: number;
  name: string;
  arguments: Record<string, string>;
}

export type McpCompletionRequest = {
  persona_id: number;
  argument_name: string;
  value: string;
  context_arguments: Record<string, string>;
} & ({ prompt_name: string } | { uri_template: string });

export interface McpCompletion {
  values: string[];
  has_more: boolean;
}
