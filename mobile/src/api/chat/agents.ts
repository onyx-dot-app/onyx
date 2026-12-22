import { useCallback, useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { AgentUserState } from "@onyx-ai/shared/api";

import { apiFetch } from "@/api/client";
import { QUERY_KEYS } from "@/api/query-keys";
import {
  DEFAULT_AGENT_ID,
  MinimalAgent,
  resolvePinnedAgents,
  withUserPolicies,
} from "@/chat/agents";
import { useCurrentUser } from "@/hooks/useCurrentUser";
import { useSession } from "@/state/session";

// The agents the user can read. For a signed-in user, each carries the
// user's own setting; a guest has no states and keeps the organization's.
export function useAgents() {
  const serverUrl = useSession((state) => state.serverUrl);
  const { data: user } = useCurrentUser();
  const query = useQuery({
    queryKey: QUERY_KEYS.agents(serverUrl),
    // No serverUrl → `getBaseUrl()` throws, so stay idle until connected.
    enabled: serverUrl !== null,
    queryFn: ({ signal }) => apiFetch<MinimalAgent[]>("/persona", { signal }),
    refetchInterval: 60_000,
  });
  const statesEnabled = serverUrl !== null && !!user && !user.is_anonymous_user;
  const states = useQuery({
    queryKey: QUERY_KEYS.agentStates(serverUrl),
    enabled: statesEnabled,
    queryFn: ({ signal }) =>
      apiFetch<AgentUserState[]>("/persona/states", { signal }),
    refetchInterval: 60_000,
  });
  // Without the user's states, the organization's settings would pick an
  // agent the user turned off; wait for them unless they fail to load.
  const statesPending = statesEnabled && !states.data && !states.isError;
  const agents = useMemo(() => {
    if (statesPending) return [];
    return query.data && states.data
      ? withUserPolicies(query.data, states.data)
      : (query.data ?? []);
  }, [query.data, states.data, statesPending]);
  // A new chat can pick its agent: the list and the states have loaded or failed.
  const agentsReady = (!!query.data || query.isError) && !statesPending;
  return {
    ...query,
    isLoading: query.isLoading || statesPending,
    agents,
    agentsReady,
  };
}

// Sidebar rail agents (see resolvePinnedAgents) + an auto-pin action.
export function usePinnedAgents() {
  const { agents } = useAgents();
  const { data: user } = useCurrentUser();
  const serverUrl = useSession((state) => state.serverUrl);
  const queryClient = useQueryClient();

  const pinnedIds = user?.preferences.pinned_assistants;

  const pinnedAgents = useMemo<MinimalAgent[]>(
    () => resolvePinnedAgents(agents, pinnedIds),
    [agents, pinnedIds],
  );

  // Append to the pinned list and PATCH the full ordered ids, then refetch the user.
  // Never pins id 0; best-effort.
  const ensurePinned = useCallback(
    async (agent: MinimalAgent) => {
      if (agent.id === DEFAULT_AGENT_ID) return;
      if (pinnedAgents.some((a) => a.id === agent.id)) return;
      const orderedIds = [...pinnedAgents.map((a) => a.id), agent.id];
      try {
        // The pin list does not turn on an agent the user disabled; picking
        // it adds it first. An agent the user cannot add answers 404.
        await apiFetch<void>(`/persona/${agent.id}/preference`, {
          method: "PUT",
          body: { enabled: true },
        }).catch(() => undefined);
        await apiFetch<void>("/user/pinned-assistants", {
          method: "PATCH",
          body: { ordered_assistant_ids: orderedIds },
        });
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: QUERY_KEYS.me(serverUrl) }),
          queryClient.invalidateQueries({
            queryKey: QUERY_KEYS.agentStates(serverUrl),
          }),
        ]);
      } catch {}
    },
    [pinnedAgents, queryClient, serverUrl],
  );

  return { pinnedAgents, ensurePinned };
}
