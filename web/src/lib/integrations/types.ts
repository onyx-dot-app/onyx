import type { GroupSettingRow } from "@/lib/skills/sharing";
import type {
  MinimalUserSnapshot,
  EffectivePolicy,
  IntegrationAuthMethod,
  IntegrationAuthMode,
  IntegrationKind,
  IntegrationShape,
  PluginInstallationPolicy,
  CatalogEntryProduct,
  CatalogIntegrationView,
  CatalogProductInput,
  CatalogProductView,
  CatalogSetupStep,
  ConnectionTestResult,
  DetectedSignIn,
  IntegrationAccessScope,
  IntegrationActionView,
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
  IndexOnlyConfig,
  McpServerConfigView,
  MemberProductView,
  AdminIntegration,
  AdminIntegrationDetail,
  ConnectionState,
  CredentialField,
  IntegrationActionsResponse,
  MemberAction,
  OAuthClientView,
  RequestedServer,
  IntegrationActionsUpdate,
  IntegrationCreate,
  IntegrationUpdate,
  OAuthClientInput,
  OAuthTokenEndpointAuthMethod,
  OpenApiConfigInput,
  OpenApiConfigView,
} from "@onyx-ai/shared/api";

export type {
  EffectivePolicy,
  IntegrationAuthMethod,
  IntegrationAuthMode,
  IntegrationGroupSettingView,
  IntegrationKind,
  IntegrationOAuthProviderMode,
  IntegrationShape,
  PluginInstallationPolicy,
  CatalogEntryProduct,
  CatalogIntegrationView,
  CatalogProductInput,
  CatalogProductView,
  CatalogSetupStep,
  ConnectionTestResult,
  DetectedSignIn,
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
  IntegrationActionsUpdate,
  IntegrationCreate,
  IntegrationUpdate,
  OAuthClientInput,
  OAuthTokenEndpointAuthMethod,
  OpenApiConfigInput,
  OpenApiConfigView,
  IndexOnlyConfig,
};
/** An integration server is remote, so it never uses the local STDIO transport. */
export type McpTransport = "STREAMABLE_HTTP" | "SSE";
export type LinkValue = "inherit" | PolicyValue;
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

/** The groups of the catalog page, in order. */
export const CATALOG_CATEGORIES = [
  "productivity",
  "development",
  "communication",
  "sales",
] as const;
export type CatalogCategory = (typeof CATALOG_CATEGORIES)[number];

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

export type IntegrationConfig = IntegrationCreate["config"];

export type IntegrationConfigView =
  | McpServerConfigView
  | GraphQLConfig
  | IndexOnlyConfig
  | OpenApiConfigView;

export interface MemberActionPolicies {
  users_can_save_always_allow: boolean;
  actions: MemberAction[];
}

export interface IntegrationOAuthCallbackResult {
  integration_id: number;
  return_path: string | null;
}

/** A policy that a person saves: Allow, Ask or Blocked, from the least
 *  strict to the most strict. Auto is a chat's approval mode, never saved;
 *  the chat's mode decides what Ask does. */
export type PolicyValue = Exclude<EffectivePolicy, "auto">;

/** The admin's edits of who gets an integration, over its stored access. */
export interface IntegrationAccessDraft {
  /** Null keeps the stored organization setting. */
  policy: IntegrationAvailability | null;
  /** By group ID; null removes the group's setting. */
  groupEdits: ReadonlyMap<number, GroupSettingRow | null>;
  removedUserIds: ReadonlySet<string>;
  /** The users that the picker added. */
  stagedUsers: MinimalUserSnapshot[];
}
