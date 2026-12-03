import { ValidSources } from "@/lib/connectors/types/source";
import { ToolSnapshot } from "@/lib/tools/types";
import { DocumentSetSummary, MinimalUserSnapshot } from "@/lib/types";
import type { PermissionsOf } from "@/lib/permissions/resource-actions";
import type { LinkValue } from "@/lib/integrations/types";

// ── Domain / application types ────────────────────────────────────────────────

export interface AgentHierarchyNode {
  id: number;
  raw_node_id: string;
  display_name: string;
  link: string | null;
  source: ValidSources;
  node_type: string;
}

export interface AgentAttachedDocument {
  id: string;
  title: string;
  link: string | null;
  parent_id: number | null;
  last_modified: string | null;
  last_synced: string | null;
  source: ValidSources | null;
}

export interface AgentStarterMessage {
  name: string;
  message: string;
}

export interface AgentLabel {
  id: number;
  name: string;
}

export type PersonaSharePermission = "EDITOR" | "VIEWER";

export type PersonaAccessLevel = "OWNER" | "EDITOR" | "VIEWER";

export type PersonaSharingStatus = "PRIVATE" | "SHARED" | "PUBLIC";

export interface PersonaUserShare {
  user: MinimalUserSnapshot;
  permission: PersonaSharePermission;
}

export interface PersonaGroupShare {
  group_id: number;
  group_name: string;
  permission: PersonaSharePermission;
}

export interface PersonaOwnerGroup {
  id: number;
  name: string;
}

/** `persona__integration.action_settings`. A missing key inherits. */
export interface AgentActionSettings {
  default?: LinkValue;
  actions?: Record<string, LinkValue>;
  /** Per action key: argument name to value template. The model does not see
   * these arguments. A template is literal text with `{{header.Name}}`
   * placeholders, filled from the chat request headers. */
  argument_overrides?: Record<string, Record<string, string>>;
}

export interface AgentIntegrationInput {
  integration_id: number;
  action_settings: AgentActionSettings;
}

export interface AgentIntegrationLink extends AgentIntegrationInput {
  integration_name: string;
}

export interface MinimalAgent {
  id: number;
  name: string;
  description: string;
  tools: ToolSnapshot[];
  starter_messages: AgentStarterMessage[] | null;
  document_sets: DocumentSetSummary[];
  hierarchy_node_count?: number;
  attached_document_count?: number;
  knowledge_sources?: ValidSources[];
  default_model_configuration_id?: number | null;
  uploaded_image_id?: string;
  icon_name?: string;
  is_public: boolean;
  is_listed: boolean;
  display_priority: number | null;
  is_featured: boolean;
  builtin_persona: boolean;
  labels?: AgentLabel[];
  owner: MinimalUserSnapshot | null;
  // per-action affordance map stamped by the list endpoints; empty/absent → fail-closed
  permissions?: PermissionsOf<"Agent">;
  owner_group: PersonaOwnerGroup | null;
  // Requesting user's computed access, set by the list/detail endpoints
  user_permission: PersonaAccessLevel | null;
}

export interface Agent extends MinimalAgent {
  user_file_ids: string[];
  users: MinimalUserSnapshot[];
  groups: number[];
  hierarchy_nodes?: AgentHierarchyNode[];
  attached_documents?: AgentAttachedDocument[];
  system_prompt: string | null;
  replace_base_system_prompt: boolean;
  task_prompt: string | null;
  datetime_aware: boolean;
}

export interface FullAgent extends Agent {
  search_start_date: string | null;
  // per-action affordance map for the requesting user; stamped by GET /persona/{id}
  permissions: PermissionsOf<"Agent">;
  user_shares: PersonaUserShare[];
  group_shares: PersonaGroupShare[];
  public_permission: PersonaSharePermission;
  sharing_status: PersonaSharingStatus;
  admin_count: number;
  ownership_vacant: boolean;
  integrations: AgentIntegrationLink[];
}

// ── Upsert / API parameter types ──────────────────────────────────────────────

export interface AgentUpsertParameters {
  name: string;
  description: string;
  system_prompt: string;
  replace_base_system_prompt: boolean;
  task_prompt: string;
  datetime_aware: boolean;
  document_set_ids: number[];
  // Sharing fields: omit on update — the share dialog owns sharing for
  // saved agents and the backend treats absent as "leave unchanged"
  is_public?: boolean;
  default_model_configuration_id?: number | null;
  starter_messages: AgentStarterMessage[] | null;
  users?: string[];
  groups?: number[];
  tool_ids: number[];
  integrations: AgentIntegrationInput[];
  remove_image?: boolean;
  search_start_date: Date | null;
  uploaded_image_id: string | null;
  icon_name: string | null;
  is_featured: boolean;
  label_ids: number[] | null;
  user_file_ids: string[];
  hierarchy_node_ids?: number[];
  document_ids?: string[];
}

export interface AgentUpsertRequest {
  name: string;
  description: string;
  system_prompt: string;
  task_prompt: string;
  datetime_aware: boolean;
  document_set_ids: number[];
  is_public?: boolean;
  default_model_configuration_id: number | null;
  starter_messages: AgentStarterMessage[] | null;
  users?: string[];
  groups?: number[];
  tool_ids: number[];
  integrations: AgentIntegrationInput[];
  remove_image?: boolean;
  uploaded_image_id: string | null;
  icon_name: string | null;
  search_start_date: Date | null;
  is_featured: boolean;
  display_priority: number | null;
  label_ids: number[] | null;
  user_file_ids: string[] | null;
  replace_base_system_prompt: boolean;
  hierarchy_node_ids: number[];
  document_ids: string[];
}

export interface PaginatedAgentsResponse {
  items: Agent[];
  total_items: number;
}

export interface DefaultAssistantConfiguration {
  tool_ids: number[];
  system_prompt: string | null;
  default_system_prompt: string;
}
