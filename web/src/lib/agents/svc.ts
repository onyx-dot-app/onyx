import type { PinnedAssistantsResponse } from "@onyx-ai/shared/api";
import type {
  AgentBulkActionRequest,
  AgentBulkResponse,
  AgentBulkShareRequest,
  AgentInstallationPolicyRequest,
  PersonaPatchRequest,
  PersonaUpsertRequest,
} from "@onyx-ai/shared/api";
import {
  AgentUpsertParameters,
  PersonaSharePermission,
} from "@/lib/agents/types";

/**
 * Maps client-facing AgentUpsertParameters to the wire shape expected by the
 * API. `display_priority` is always sent as null because ordering is managed
 * server-side via the dedicated display-priorities endpoint.
 */
function buildAgentUpsertRequest(
  params: AgentUpsertParameters
): PersonaUpsertRequest {
  return {
    name: params.name,
    description: params.description,
    system_prompt: params.system_prompt,
    task_prompt: params.task_prompt,
    document_set_ids: params.document_set_ids,
    is_public: params.is_public,
    uploaded_image_id: params.uploaded_image_id,
    icon_name: params.icon_name,
    groups: params.groups,
    users: params.users,
    tool_ids: params.tool_ids,
    // The server applies these defaults to a field that the request omits.
    integrations: params.integrations.map(
      ({ integration_id, action_settings }) => ({
        integration_id,
        action_settings: {
          default: action_settings.default ?? "inherit",
          actions: action_settings.actions ?? {},
          argument_overrides: action_settings.argument_overrides ?? {},
        },
      })
    ),
    remove_image: params.remove_image,
    search_start_date: params.search_start_date?.toISOString() ?? null,
    datetime_aware: params.datetime_aware,
    default_model_configuration_id:
      params.default_model_configuration_id ?? null,
    starter_messages: params.starter_messages ?? null,
    display_priority: null,
    label_ids: params.label_ids ?? null,
    user_file_ids: params.user_file_ids ?? null,
    replace_base_system_prompt: params.replace_base_system_prompt,
    hierarchy_node_ids: params.hierarchy_node_ids ?? [],
    document_ids: params.document_ids ?? [],
  };
}

/** Extracts `detail` from a non-OK JSON response body, falling back to `fallback`. */
export async function parseErrorDetail(res: Response, fallback: string) {
  try {
    const body = await res.json();
    return typeof body?.detail === "string" ? body.detail : fallback;
  } catch {
    return fallback;
  }
}

/**
 * Creates a new agent. Returns the raw Response so the caller can read the
 * created agent's ID from the body.
 */
export async function createAgent(
  params: AgentUpsertParameters
): Promise<Response> {
  return fetch("/api/persona", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(buildAgentUpsertRequest(params)),
    credentials: "include",
  });
}

/**
 * Updates an existing agent. Returns the raw Response so the caller can
 * inspect the updated fields.
 */
export async function updateAgent(
  id: number,
  params: AgentUpsertParameters
): Promise<Response> {
  return fetch(`/api/persona/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(buildAgentUpsertRequest(params)),
    credentials: "include",
  });
}

/**
 * Saves some fields of an agent; the others keep their stored values, also
 * those that the agent as the viewer reads it lacks, such as a model the
 * viewer cannot use. Throws on failure with the server's message.
 */
export async function patchAgent(
  agentId: number,
  fields: PersonaPatchRequest
): Promise<void> {
  const res = await fetch(`/api/persona/${agentId}/fields`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(fields),
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to save the agent"));
  }
}

/** A new avatar: an uploaded image, or an icon (null is the default). */
export type AgentAvatarChange =
  | { uploaded_image_id: string; icon_name: null }
  | { uploaded_image_id: null; icon_name: string | null };

/** Deletes an agent. Throws on failure. */
export async function deleteAgent(agentId: number): Promise<void> {
  const res = await fetch(`/api/persona/${agentId}`, {
    method: "DELETE",
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to delete agent"));
  }
}

/**
 * Uploads an agent avatar image. Returns the server-assigned file ID on
 * success, or null if the upload fails.
 */
export async function uploadFile(file: File): Promise<string | null> {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch("/api/admin/persona/upload-image", {
    method: "POST",
    body: formData,
    credentials: "include",
  });
  if (!res.ok) {
    return null;
  }
  return ((await res.json()) as { file_id: string }).file_id;
}

/**
 * Updates the agent's sharing settings (users, groups, public flag, labels).
 * Group sharing is EE-only — groupIds are silently dropped when enterprise
 * features are disabled. Returns an error string on failure, null on success.
 */
export async function updateAgentSharedStatus(
  agentId: number,
  userIds: string[],
  groupIds: number[],
  isPublic: boolean | undefined,
  isPaidEnterpriseFeaturesEnabled: boolean,
  labelIds?: number[]
): Promise<string | null> {
  const groupSharesDiscarded =
    !isPaidEnterpriseFeaturesEnabled && groupIds.length > 0;

  try {
    const res = await fetch(`/api/persona/${agentId}/share`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        user_ids: userIds,
        group_ids: isPaidEnterpriseFeaturesEnabled ? groupIds : undefined,
        is_public: isPublic,
        label_ids: labelIds,
      }),
    });
    if (res.ok) {
      return groupSharesDiscarded
        ? "Group sharing is an enterprise-only feature; groups were not added."
        : null;
    }
    return (
      ((await res.json()) as { detail?: string }).detail ?? "Unknown error"
    );
  } catch {
    return "Network error. Please check your connection and try again.";
  }
}

export interface AgentShareUpdatePayload {
  user_shares?: {
    user_id: string;
    permission: PersonaSharePermission;
  }[];
  group_shares?: {
    group_id: number;
    permission: PersonaSharePermission;
  }[];
  is_public?: boolean;
  public_permission?: PersonaSharePermission;
  label_ids?: number[];
}

export async function updateAgentShares(
  agentId: number,
  payload: AgentShareUpdatePayload,
  isPaidEnterpriseFeaturesEnabled: boolean
): Promise<string | null> {
  const groupSharesDiscarded =
    !isPaidEnterpriseFeaturesEnabled &&
    !!payload.group_shares &&
    payload.group_shares.length > 0;

  try {
    const res = await fetch(`/api/persona/${agentId}/share`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...payload,
        group_shares: isPaidEnterpriseFeaturesEnabled
          ? payload.group_shares
          : undefined,
      }),
      credentials: "include",
    });

    if (res.ok) {
      return groupSharesDiscarded
        ? "Group sharing is an enterprise-only feature; group shares were not applied."
        : null;
    }

    return await parseErrorDetail(res, "Failed to update agent shares");
  } catch {
    return "Network error. Please check your connection and try again.";
  }
}

export async function transferAgentOwnership(
  agentId: number,
  payload:
    | { new_owner_user_id: string; new_owner_group_id?: never }
    | { new_owner_group_id: number; new_owner_user_id?: never }
): Promise<string | null> {
  try {
    const res = await fetch(`/api/persona/${agentId}/transfer-ownership`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      credentials: "include",
    });

    if (res.ok) {
      return null;
    }

    return await parseErrorDetail(res, "Failed to transfer ownership");
  } catch {
    return "Network error. Please check your connection and try again.";
  }
}

export async function removeSelfFromAgentShares(
  agentId: number
): Promise<string | null> {
  try {
    const res = await fetch(`/api/persona/${agentId}/share/me`, {
      method: "DELETE",
      credentials: "include",
    });

    if (res.ok) {
      return null;
    }

    return await parseErrorDetail(res, "Failed to remove access");
  } catch {
    return "Network error. Please check your connection and try again.";
  }
}

/**
 * Sets the agent's featured status. Admin-only endpoint.
 * Returns an error string on failure, null on success.
 */
export async function updateAgentFeaturedStatus(
  agentId: number,
  isFeatured: boolean
): Promise<string | null> {
  try {
    const res = await fetch(`/api/admin/persona/${agentId}/featured`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_featured: isFeatured }),
    });
    if (res.ok) return null;
    return (
      ((await res.json()) as { detail?: string }).detail ?? "Unknown error"
    );
  } catch {
    return "Network error. Please check your connection and try again.";
  }
}

/** Flips the agent's featured status. Admin-only. Throws on failure. */
export async function toggleAgentFeatured(
  agentId: number,
  currentlyFeatured: boolean
): Promise<void> {
  const res = await fetch(`/api/admin/persona/${agentId}/featured`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ is_featured: !currentlyFeatured }),
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, "Failed to toggle featured status")
    );
  }
}

/**
 * Flips the agent's listed status. Unlisted agents are hidden from the
 * explore list but remain accessible via direct link. Throws on failure.
 */
export async function toggleAgentListed(
  agentId: number,
  currentlyListed: boolean
): Promise<void> {
  const res = await fetch(`/api/admin/persona/${agentId}/listed`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ is_listed: !currentlyListed }),
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to toggle visibility"));
  }
}

/** Sets an agent's organization and group settings. Throws on failure. */
export async function setAgentInstallationPolicy(
  agentId: number,
  request: AgentInstallationPolicyRequest
): Promise<void> {
  const res = await fetch(`/api/admin/persona/${agentId}/installation-policy`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, "Failed to save the access policy")
    );
  }
}

/** Adds or disables the agent for the user. Throws on failure. */
export async function setAgentEnabled(
  agentId: number,
  enabled: boolean
): Promise<void> {
  const res = await fetch(`/api/persona/${agentId}/preference`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to update the agent"));
  }
}

/** Changes the access of many agents, or deletes them. The server changes
 * each agent on its own and reports each one that failed. Throws when the
 * request fails as a whole. */
export async function bulkUpdateAgents(
  request: AgentBulkShareRequest | AgentBulkActionRequest
): Promise<AgentBulkResponse> {
  const res = await fetch("/api/admin/agents/bulk", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res, "Failed to update agents"));
  }
  return (await res.json()) as AgentBulkResponse;
}

/**
 * Bulk-updates display order for agents in the admin panel. Used after
 * drag-and-drop reordering. Throws on failure.
 */
export async function updateAgentDisplayPriorities(
  displayPriorityMap: Record<string, number>
): Promise<void> {
  const res = await fetch("/api/admin/agents/display-priorities", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ display_priority_map: displayPriorityMap }),
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, "Failed to update agent order")
    );
  }
}

/**
 * Replaces the user's full ordered list of pinned agents. The order of the
 * array determines sidebar display order. Resolves to the ids the server
 * kept. Throws on failure.
 */
export async function pinAgents(pinnedAgentIds: number[]): Promise<number[]> {
  const res = await fetch(`/api/user/pinned-assistants`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ordered_assistant_ids: pinnedAgentIds }),
  });
  if (!res.ok) {
    throw new Error("Failed to update pinned assistants");
  }
  // An old pod of a rolling deploy saves the list as sent and answers null.
  const saved: PinnedAssistantsResponse | null = await res.json();
  return saved?.ordered_assistant_ids ?? pinnedAgentIds;
}
