import { useQuery } from "@tanstack/react-query";

import { apiFetch } from "@/api/client";
import { QUERY_KEYS } from "@/api/query-keys";
import { useSession } from "@/state/session";

export interface AvailableTool {
  id: number;
  plugin_ids?: string[];
}

const EMPTY_TOOLS: AvailableTool[] = [];

export function useAvailableTools() {
  const serverUrl = useSession((state) => state.serverUrl);
  const query = useQuery({
    queryKey: QUERY_KEYS.availableTools(serverUrl),
    enabled: serverUrl !== null,
    queryFn: ({ signal }) => apiFetch<AvailableTool[]>("/tool", { signal }),
    refetchInterval: 60_000,
  });

  const tools = Array.isArray(query.data) ? query.data : EMPTY_TOOLS;
  return {
    ...query,
    isSuccess: query.isSuccess && Array.isArray(query.data),
    tools,
  };
}
