import { useCallback, useEffect, useRef, useState } from "react";

interface UsePreferredToolsArgs {
  chatSessionId: string | null;
  agentId: number | undefined;
  projectId: number | null;
}

export interface PreferredTools {
  preferredToolId: number | null;
  togglePreferredTool: (toolId: number) => void;
  preferTool: (toolId: number) => void;
  clearPreferredTool: () => void;
}

export function usePreferredTools({
  chatSessionId,
  agentId,
  projectId,
}: UsePreferredToolsArgs): PreferredTools {
  const [preferredToolId, setPreferredToolId] = useState<number | null>(null);
  const previousChatSessionId = useRef<string | null>(chatSessionId);
  const previousAgentId = useRef<number | undefined>(agentId);
  const previousProjectId = useRef<number | null>(projectId);

  useEffect(() => {
    const previousId = previousChatSessionId.current;
    previousChatSessionId.current = chatSessionId;
    if (previousId !== null && previousId !== chatSessionId) {
      setPreferredToolId(null);
    }
  }, [chatSessionId]);

  /*
   * Only known→known counts as a switch; the unresolved step after a send must not clear the
   * preference that send just used.
   */
  useEffect(() => {
    if (agentId === undefined) return;
    const previousId = previousAgentId.current;
    previousAgentId.current = agentId;
    if (previousId !== undefined && previousId !== agentId) {
      setPreferredToolId(null);
    }
  }, [agentId]);

  useEffect(() => {
    const previousId = previousProjectId.current;
    previousProjectId.current = projectId;
    if (previousId !== projectId) setPreferredToolId(null);
  }, [projectId]);

  const togglePreferredTool = useCallback((toolId: number) => {
    setPreferredToolId((current) => (current === toolId ? null : toolId));
  }, []);

  const preferTool = useCallback((toolId: number) => {
    setPreferredToolId(toolId);
  }, []);

  const clearPreferredTool = useCallback(() => setPreferredToolId(null), []);

  return {
    preferredToolId,
    togglePreferredTool,
    preferTool,
    clearPreferredTool,
  };
}
