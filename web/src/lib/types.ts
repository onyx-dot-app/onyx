import { Agent } from "@/lib/agents/types";
import type { ReasoningEffortOverride } from "@/lib/languageModels/types";
import type { Locale } from "@/i18n/config";
import type {
  InterfaceFont,
  Motion,
  PopupDismissal,
  ResponseFont,
} from "@/lib/appearance/preferences";
import type { Credential } from "@/lib/credentials/types";
import type { Connector } from "@/lib/connectors/types";
import { ConnectorCredentialPairStatus } from "@/lib/connectors/types";
import type { PermissionsOf } from "@/lib/permissions/resource-actions";
// Imported from the module itself, not the barrel: the barrel re-exports
// shapes that import from here, and the enum is a runtime value.
import { ValidSources } from "@/lib/connectors/types/source";

export enum ThemePreference {
  LIGHT = "light",
  DARK = "dark",
  SYSTEM = "system",
}

export interface UserPreferences {
  // TODO: rename to agent — https://linear.app/onyx-app/issue/ENG-3766
  chosen_assistants: number[] | null;
  visible_assistants: number[];
  hidden_assistants: number[];
  pinned_assistants?: number[];
  default_model: string | null;
  recent_assistants: number[];
  auto_scroll: boolean;
  shortcut_enabled: boolean;
  temperature_override_enabled: boolean;
  temperature_default?: number | null;
  reasoning_effort_default?: ReasoningEffortOverride | null;
  theme_preference: ThemePreference | null;
  // UI language, mirrors the backend SupportedLanguage enum
  language: Locale | null;
  chat_background: string | null;
  default_app_mode: "AUTO" | "CHAT" | "SEARCH";
  interface_font: InterfaceFont;
  response_font: ResponseFont;
  motion: Motion;
  popup_dismissal: PopupDismissal;
  dynamic_conversations: boolean;
  // Input preferences
  paste_as_tile?: boolean;
  interrupt_on_send?: boolean;
  // Voice preferences
  voice_auto_send?: boolean;
  voice_auto_playback?: boolean;
  voice_playback_speed?: number;
}

export interface MemoryFile {
  path: string;
  content: string;
  updated_at: string;
}

export interface MemoryRevisionChange {
  path: string;
  removed: string[];
  added: string[];
}

/** One change to the user's memory: from a chat, a dream or an undo. */
export interface MemoryRevision {
  id: number;
  created_at: string;
  source: "chat" | "dream" | "undo";
  chat_session_id: string | null;
  undone_at: string | null;
  changes: MemoryRevisionChange[];
}

export interface UserPersonalization {
  /** Full name. SCIM provisioning keeps it in sync with the IdP. */
  name: string;
  /** The name Onyx calls the user. Empty means it uses the full name. */
  preferred_name: string;
  /** Work role. See `WORK_ROLE_OPTIONS` for the values the web app offers. */
  role: string;
  memories: MemoryFile[];
  use_memories: boolean;
  enable_memory_tool: boolean;
  /** Offers the past-chat search tool. */
  search_past_chats: boolean;
  user_preferences: string;
}

export enum AccountType {
  STANDARD = "STANDARD",
  BOT = "BOT",
  EXT_PERM_USER = "EXT_PERM_USER",
  SERVICE_ACCOUNT = "SERVICE_ACCOUNT",
  ANONYMOUS = "ANONYMOUS",
}

export enum Permission {
  BASIC_ACCESS = "basic",
  READ_CONNECTORS = "read:connectors",
  READ_DOCUMENT_SETS = "read:document_sets",
  READ_AGENTS = "read:agents",
  READ_USERS = "read:users",
  READ_USER_GROUPS = "read:user_groups",
  ADD_AGENTS = "add:agents",
  MANAGE_AGENTS = "manage:agents",
  MANAGE_DOCUMENT_SETS = "manage:document_sets",
  MANAGE_CONNECTORS = "manage:connectors",
  MANAGE_LLMS = "manage:llms",
  READ_AGENT_ANALYTICS = "read:agent_analytics",
  MANAGE_ACTIONS = "manage:actions",
  READ_QUERY_HISTORY = "read:query_history",
  MANAGE_USER_GROUPS = "manage:user_groups",
  MANAGE_PLUGINS = "manage:plugins",
  CREATE_USER_API_KEYS = "create:user_api_keys",
  MANAGE_SERVICE_ACCOUNT_API_KEYS = "manage:service_account_api_keys",
  MANAGE_BOTS = "manage:bots",
  FULL_ADMIN_PANEL_ACCESS = "admin",
}

export const ACCOUNT_TYPE_LABELS: Record<AccountType, string> = {
  [AccountType.STANDARD]: "Standard",
  [AccountType.BOT]: "Slack Bot",
  [AccountType.EXT_PERM_USER]: "External User",
  [AccountType.SERVICE_ACCOUNT]: "Service Account",
  [AccountType.ANONYMOUS]: "Anonymous",
};

export enum UserStatus {
  ACTIVE = "active",
  INACTIVE = "inactive",
  INVITED = "invited",
  REQUESTED = "requested",
}

export const USER_STATUS_LABELS: Record<UserStatus, string> = {
  [UserStatus.ACTIVE]: "Active",
  [UserStatus.INACTIVE]: "Inactive",
  [UserStatus.INVITED]: "Invite Pending",
  [UserStatus.REQUESTED]: "Request to Join",
};

export interface User {
  id: string;
  email: string;
  is_active: boolean;
  is_superuser: boolean;
  is_verified: boolean;
  account_type: AccountType;
  preferences: UserPreferences;
  token_expires_at?: string;
  is_cloud_superuser?: boolean;
  team_name: string | null;
  /** The workspace of this session. Set only on multi-tenant deployments. */
  tenant_id?: string | null;
  /** Null when the user has no profile photo. See `buildUserProfileImageUrl`. */
  profile_image_file_id?: string | null;
  is_anonymous_user?: boolean;
  // If user does not have a configured password
  // (i.e.) they are using an oauth flow
  // or are in a no-auth situation
  // we don't want to show them things like the reset password
  // functionality
  password_configured?: boolean;
  tenant_info?: TenantInfo | null;
  personalization?: UserPersonalization;
  effective_permissions?: string[];
  is_admin?: boolean;
  // True if the user manages any group (drives manager nav visibility).
  is_group_manager?: boolean;
  // effective tokens plus the scoped manager bundle; source for coarse admin-reach
  // checks (nav, page access). Server-computed so the client never re-derives policy.
  admin_capabilities?: string[];
}

export interface TenantInfo {
  new_tenant?: NewTenantInfo | null;
  invitation?: NewTenantInfo | null;
}

export interface NewTenantInfo {
  tenant_id: string;
  number_of_users: number;
}

export interface AllUsersResponse {
  accepted: User[];
  invited: User[];
  slack_users: User[];
  accepted_pages: number;
  invited_pages: number;
  slack_users_pages: number;
}

export interface AcceptedUserSnapshot {
  id: string;
  email: string;
  is_active: boolean;
}

export interface InvitedUserSnapshot {
  email: string;
}

export interface MinimalUserSnapshot {
  id: string;
  email: string;
}

export type ValidInputTypes =
  | "load_state"
  | "poll"
  | "event"
  | "slim_retrieval";
export type ValidStatuses =
  | "invalid"
  | "success"
  | "completed_with_errors"
  | "canceled"
  | "interrupted"
  | "failed"
  | "in_progress"
  | "not_started";
export type TaskStatus = "PENDING" | "STARTED" | "SUCCESS" | "FAILURE";
export type Feedback = "like" | "dislike" | "mixed";
export type AccessType =
  | "public"
  | "private"
  | "sync"
  | "sync_restricted"
  | "personal";
export type ProcessingMode = "REGULAR";
export type SessionType = "Chat" | "Search" | "Slack";

export interface DocumentBoostStatus {
  document_id: string;
  semantic_id: string;
  link: string;
  boost: number;
  hidden: boolean;
}

export interface FailedConnectorIndexingStatus {
  cc_pair_id: number;
  name: string;
  error_msg: string | null;
  is_deletable: boolean;
  connector_id: number;
  credential_id: number;
}

export interface IndexAttemptSnapshot {
  id: number;
  status: ValidStatuses | null;
  from_beginning: boolean;
  new_docs_indexed: number;
  docs_removed_from_index: number;
  total_docs_indexed: number;
  error_msg: string | null;
  error_count: number;
  /** Unresolved errors, whole entities such as a drive or channel included. */
  open_error_count: number;
  /** Unresolved document-level errors, the ones a targeted reindex can retry. */
  open_doc_error_count: number;
  full_exception_trace: string | null;
  time_started: string | null;
  time_updated: string;
  /** When a finished attempt ended. `time_updated` also moves on checkpoint cleanup. */
  time_finished: string | null;
  /** Indexed under the FUTURE search settings of a running model switch. */
  is_new_model: boolean;
  /** A one-off run over a window outside the pair's incremental cursor, such as an added scope. */
  is_backfill: boolean;
  /** Set for an attempt that lists, converts and indexes in separate stages. */
  progress?: IndexAttemptProgress | null;
}

/** Mirror of `onyx.server.documents.models.IndexAttemptProgress`. */
export interface IndexAttemptProgress {
  /** False while the listing runs. The totals are then not final. */
  listing_done: boolean;
  docs_listed: number;
  docs_skipped: number;
  docs_indexed: number;
  docs_failed: number;
  batches_listed: number;
  batches_converted: number;
  batches_indexed: number;
  /** Set when the listing is done. */
  batches_total: number | null;
  /** Seconds until the slowest stage finishes at its rate so far. */
  eta_seconds: number | null;
}

// Mirror of `onyx.db.index_attempt_metrics_models.IndexAttemptStage`. The
// declaration order is the canonical pipeline order, which the API serializes
// and the stage details popover renders. Keep in sync with the Python enum.
export const INDEX_ATTEMPT_STAGES = [
  "CONNECTOR_VALIDATION",
  "PERMISSION_VALIDATION",
  "CHECKPOINT_LOAD",
  "CONNECTOR_FETCH",
  "HIERARCHY_UPSERT",
  "DOC_BATCH_STORE",
  "DOC_BATCH_ENQUEUE",
  "CONVERSION_QUEUE_WAIT",
  "STUB_BATCH_LOAD",
  "CONVERSION",
  "CONVERSION_DOC_BATCH_STORE",
  "CONVERSION_DISPATCH",
  "QUEUE_WAIT",
  "DOCPROCESSING_SETUP",
  "BATCH_LOAD",
  "DOC_DB_PREPARE",
  "IMAGE_PROCESSING",
  "CHUNKING",
  "CONTEXTUAL_RAG",
  "EMBEDDING",
  "EMBEDDING_RATE_LIMIT_WAIT",
  "EMBEDDING_PROVIDER_THROTTLE_WAIT",
  "DOC_LOCK_ACQUIRE_WAIT",
  "ENRICHMENT_PREP",
  "VECTOR_DB_WRITE",
  "POST_INDEX_DB_UPDATE",
  "COORD_LOCK_ACQUIRE_WAIT",
  "COORDINATION_UPDATE",
  "FINALIZATION",
  "GC_COLLECT",
  "BATCH_UNACCOUNTED",
  "BATCH_TOTAL",
] as const;

export type IndexAttemptStage = (typeof INDEX_ATTEMPT_STAGES)[number];

export type StageScope = "ATTEMPT_LEVEL" | "BATCH_LEVEL";

export interface IndexAttemptStageMetric {
  stage: IndexAttemptStage;
  scope: StageScope;
  event_count: number;
  total_duration_ms: number;
  avg_duration_ms: number | null;
  std_dev_duration_ms: number | null;
  min_duration_ms: number | null;
  max_duration_ms: number | null;
  time_first_event: string | null;
  time_last_event: string | null;
}

export interface IndexAttemptStageMetricsResponse {
  index_attempt_id: number;
  stages: IndexAttemptStageMetric[];
}

export interface ConnectorStatus<ConnectorConfigType, ConnectorCredentialType> {
  cc_pair_id: number;
  name: string;
  connector: Connector<ConnectorConfigType>;
  credential: Credential<ConnectorCredentialType>;
  access_type: AccessType;
  groups: number[];
}

export interface ConnectorIndexingStatus<
  ConnectorConfigType,
  ConnectorCredentialType,
> extends ConnectorStatus<ConnectorConfigType, ConnectorCredentialType> {
  // Inlcude data only necessary for indexing statuses in admin page
  last_success: string | null;
  last_status: ValidStatuses | null;
  last_finished_status: ValidStatuses | null;
  cc_pair_status: ConnectorCredentialPairStatus;
  in_repeated_error_state: boolean;
  latest_index_attempt: IndexAttemptSnapshot | null;
  docs_indexed: number;
}

export interface ConnectorIndexingStatusLite {
  cc_pair_id: number;
  name: string;
  source: ValidSources;
  access_type: AccessType;
  in_progress: boolean;
  cc_pair_status: ConnectorCredentialPairStatus;
  last_finished_status: ValidStatuses | null;
  last_status: ValidStatuses | null;
  last_success: string | null;
  is_editable: boolean;
  // per-action affordance map for the requesting user (mirrors the write-side gate)
  permissions: PermissionsOf<"CCPair">;
  docs_indexed: number;
  in_repeated_error_state: boolean;
  latest_index_attempt_docs_indexed: number | null;
}

export interface FederatedConnectorStatus {
  id: number;
  source: ValidSources;
  name: string;
}

export interface SourceSummary {
  total_connectors: number;
  active_connectors: number;
  public_connectors: number;
  total_docs_indexed: number;
}

export interface ConnectorIndexingStatusLiteResponse {
  source: ValidSources;
  summary: SourceSummary;
  current_page: number;
  total_pages: number;
  indexing_statuses: (ConnectorIndexingStatusLite | FederatedConnectorStatus)[];
}

export interface FederatedConnectorDetail {
  id: number;
  source: ValidSources.FederatedSlack;
  name: string;
  credentials: Record<string, any>;
  config: Record<string, any>;
  oauth_token_exists: boolean;
  oauth_token_expires_at: string | null;
  document_sets: Array<{
    id: number;
    name: string;
    entities: Record<string, any>;
  }>;
}

export interface OAuthPrepareAuthorizationResponse {
  url: string;
}

export interface OAuthBaseCallbackResponse {
  success: boolean;
  message: string;
  finalize_url: string | null;
  redirect_on_success: string;
}

export interface OAuthSlackCallbackResponse extends OAuthBaseCallbackResponse {
  team_id: string;
  authed_user_id: string;
}

export interface ConfluenceAccessibleResource {
  id: string;
  name: string;
  url: string;
  scopes: string[];
  avatarUrl: string;
}

export interface OAuthConfluencePrepareFinalizationResponse {
  success: boolean;
  message: string;
  accessible_resources: ConfluenceAccessibleResource[];
}

export interface OAuthConfluenceFinalizeResponse {
  success: boolean;
  message: string;
  redirect_url: string;
}

export interface CCPairBasicInfo {
  has_successful_run: boolean;
  source: ValidSources;
  status: ConnectorCredentialPairStatus;
}

export type ConnectorSummary = {
  count: number;
  active: number;
  public: number;
  totalDocsIndexed: number;
  errors: number; // New field for error count
};

export type GroupedConnectorSummaries = Record<ValidSources, ConnectorSummary>;

// DELETION

export interface DeletionAttemptSnapshot {
  connector_id: number;
  credential_id: number;
  status: TaskStatus;
  // When the running deletion took its fence, null while it only waits to start.
  started_at: string | null;
}

// DOCUMENT SETS
export interface CCPairDescriptor<ConnectorType, CredentialType> {
  id: number;
  name: string;
  connector: Connector<ConnectorType>;
  credential: Credential<CredentialType>;
  access_type: AccessType;
}

export interface FederatedConnectorConfig {
  federated_connector_id: number;
  entities: Record<string, any>;
}

export interface FederatedConnectorDescriptor {
  id: number;
  name: string;
  source: string;
  entities: Record<string, any>;
}

// Simplified interfaces with minimal data
export interface CCPairSummary {
  id: number;
  name: string;
  source: ValidSources;
  access_type: AccessType;
}

export interface FederatedConnectorSummary {
  id: number;
  name: string;
  source: string;
  entities: Record<string, any>;
}

export interface DocumentSetSummary {
  id: number;
  name: string;
  description: string;
  cc_pair_summaries: CCPairSummary[];
  is_up_to_date: boolean;
  is_public: boolean;
  users: string[];
  groups: number[];
  // per-action affordance map for the requesting user (mirrors the write-side gate)
  permissions: PermissionsOf<"DocumentSet">;
  federated_connector_summaries: FederatedConnectorSummary[];
}

export interface Tag {
  tag_key: string;
  tag_value: string;
  source: ValidSources;
}

// STANDARD ANSWERS
export interface StandardAnswerCategory {
  id: number;
  name: string;
}

export interface StandardAnswer {
  id: number;
  keyword: string;
  answer: string;
  match_regex: boolean;
  match_any_keywords: boolean;
  categories: StandardAnswerCategory[];
}

// SLACK BOT CONFIGS

export type AnswerFilterOption =
  | "well_answered_postfilter"
  | "questionmark_prefilter";

export interface ChannelConfig {
  channel_name: string;
  respond_tag_only?: boolean;
  respond_to_bots?: boolean;
  is_ephemeral?: boolean;
  show_continue_in_web_ui?: boolean;
  respond_member_group_list?: string[];
  answer_filters?: AnswerFilterOption[];
  follow_up_tags?: string[];
  disabled?: boolean;
}

export type SlackBotResponseType = "quotes" | "citations";

export interface SlackChannelConfig {
  id: number;
  slack_bot_id: number;
  persona_id: number | null;
  persona: Agent | null;
  channel_config: ChannelConfig;
  enable_auto_filters: boolean;
  standard_answer_categories: StandardAnswerCategory[];
  is_default: boolean;
}

export interface SlackChannelDescriptor {
  id: string;
  name: string;
}

export type SlackBot = {
  id: number;
  name: string;
  enabled: boolean;
  configs_count: number;
  slack_channel_configs: Array<{
    id: number;
    is_default: boolean;
    channel_config: {
      channel_name: string;
    };
  }>;
  bot_token: string;
  app_token: string;
  user_token?: string;
};

export interface SlackBotTokens {
  bot_token: string;
  app_token: string;
  user_token?: string;
}

/* EE Only Types */
/** A member as a user group lists it: identity and access, no preferences. */
export type UserGroupMember = Pick<
  User,
  "id" | "email" | "is_active" | "is_superuser" | "is_verified" | "account_type"
>;

export interface UserGroup {
  id: number;
  name: string;
  // Empty when the list was fetched without members; use member_count.
  users: UserGroupMember[];
  member_count: number;
  active_member_count: number;
  // ids of members who manage this group (drives the Make/Revoke Manager toggle)
  manager_ids: string[];
  cc_pairs: CCPairDescriptor<any, any>[];
  document_sets: DocumentSetSummary[];
  personas: Agent[];
  is_up_to_date: boolean;
  is_up_for_deletion: boolean;
  is_default: boolean;
  // Members may start incognito chats while the workspace availability
  // setting is groups-only.
  incognito_enabled: boolean;
  // Server-stamped affordance map; fail-closed (absent = denied).
  permissions?: PermissionsOf<"UserGroup">;
}

// Mirrors `IncognitoAvailability` in backend/onyx/server/security/models.py.
export type IncognitoAvailability = "off" | "everyone" | "groups";

// Mirrors `IncognitoRecordMode` in backend/onyx/db/enums.py.
export type IncognitoRecordMode = "full_history" | "usage_only";

// Mirrors `SSRFProtectionLevel` in backend/onyx/server/security/models.py.
export type SSRFProtectionLevel =
  | "validate_all"
  | "validate_llm"
  | "allow_private_network"
  | "disabled";

// Read shape of GET /admin/security: effective, env-merged settings (see
// `SecuritySettings` in backend/onyx/server/security/models.py). Only the
// jwt_* fields are nullable, null meaning that check is off.
export interface SecuritySettings {
  user_directory_admin_only: boolean;
  incognito_availability: IncognitoAvailability;
  incognito_record_mode: IncognitoRecordMode;
  allow_connector_group_restrictions: boolean;
  track_external_idp_expiry: boolean;
  allow_same_provider_subject_relink: boolean;
  allow_renamed_account_claim: boolean;
  ssrf_protection_level: SSRFProtectionLevel;
  mask_credential_prefix: boolean;
  llm_custom_config_env_injection: boolean;
  valid_email_domains: string[];
  password_min_length: number;
  password_max_length: number;
  password_require_uppercase: boolean;
  password_require_lowercase: boolean;
  password_require_digit: boolean;
  password_require_special_char: boolean;
  password_auth_enabled: boolean;
  jwt_public_key_url: string | null;
  jwt_expected_audience: string | null;
  jwt_expected_issuer: string | null;
  audit_event_categories: AuditEventCategory[];
  audit_include_query_text: boolean;
}

export type AuditEventCategory =
  | "authentication"
  | "user_and_group_management"
  | "configuration"
  | "credential_access"
  | "data_export"
  | "chat"
  | "search"
  | "llm_gateway"
  | "file_download";

// An OCSF class of the audit stream, or the credential-access stream.
export type AuditStatusClass =
  | "authentication"
  | "account_change"
  | "user_access_management"
  | "group_management"
  | "api_activity"
  | "credential_access";

export interface AuditClassStatus {
  event_class: AuditStatusClass;
  events_last_24h: number;
  last_event_at: string | null;
}

export interface AuditStreamStatus {
  enabled: boolean;
  log_format: string;
  categories: AuditEventCategory[];
  include_query_text: boolean;
  classes: AuditClassStatus[];
}

// Federated Connector Types
export interface ConfigurationFieldSpec {
  type: string;
  description: string;
  required: boolean;
  default?: any;
  example?: any;
  secret: boolean;
  hidden_when?: Record<string, any>;
}

export interface ConfigurationSchemaResponse {
  configuration: Record<string, ConfigurationFieldSpec>;
}

// The user's OAuth connection to a federated connector.
export interface FederatedConnectorOAuthStatus {
  federated_connector_id: number;
  source: string;
  name: string;
  has_oauth_token: boolean;
  oauth_token_expires_at?: string;
  authorize_url?: string;
}

export interface FederatedConnectorCreateRequest {
  source: string;
  credentials: Record<string, any>;
  config?: Record<string, any>;
}

export interface FederatedConnectorCreateResponse {
  id: number;
  source: string;
}

export interface IndexingStatusRequest {
  secondary_index?: boolean;
  access_type_filters?: string[];
  last_status_filters?: string[];
  docs_count_operator?: ">" | "<" | "=" | null;
  docs_count_value?: number | null;
  source_to_page?: Record<ValidSources, number>;
  source?: ValidSources;
  get_all_connectors?: boolean;
}

export interface SpreadsheetSheet {
  name: string;
  csv: string;
  truncated: boolean;
}

export interface SpreadsheetPreviewData {
  sheets: SpreadsheetSheet[];
}
