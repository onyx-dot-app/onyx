import { apiFetch } from "@/api/client";

export interface AgentPreference {
  disabled_tool_ids: number[];
  disabled_plugin_ids?: string[];
}

export type AgentPreferences = Record<string, AgentPreference>;

export function getAgentPreferences(
  signal?: AbortSignal,
): Promise<AgentPreferences | null> {
  return apiFetch<AgentPreferences | null>("/user/assistant/preferences", {
    signal,
  });
}

export function patchAgentPreferences(
  agentId: number,
  disabledToolIds: number[],
  disabledPluginIds: string[],
): Promise<void> {
  return apiFetch<void>(`/user/assistant/${agentId}/preferences`, {
    method: "PATCH",
    body: {
      disabled_tool_ids: disabledToolIds,
      disabled_plugin_ids: disabledPluginIds,
    },
  });
}
