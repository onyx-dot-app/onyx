import { useQuery } from "@tanstack/react-query";

import { apiFetch } from "@/api/client";
import { QUERY_KEYS } from "@/api/query-keys";
import { useSession } from "@/state/session";

export function useAgentPluginIds(agentId: number | null): string[] | null {
  const serverUrl = useSession((state) => state.serverUrl);
  const query = useQuery({
    queryKey: QUERY_KEYS.agentPluginIds(serverUrl, agentId),
    enabled: serverUrl !== null && agentId !== null,
    queryFn: ({ signal }) =>
      apiFetch<string[]>(`/plugins/agents/${agentId ?? 0}`, { signal }),
  });
  return query.isSuccess ? query.data : null;
}
