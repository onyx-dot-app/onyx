import { useCallback, useEffect, useRef, useState } from "react";

interface UseDeepResearchToggleArgs {
  chatSessionId: string | null;
  agentId: number | undefined;
}

export interface DeepResearchToggle {
  deepResearchEnabled: boolean;
  toggleDeepResearch: () => void;
}

export function useDeepResearchToggle({
  chatSessionId,
  agentId,
}: UseDeepResearchToggleArgs): DeepResearchToggle {
  const [deepResearchEnabled, setDeepResearchEnabled] = useState(false);
  const previousChatSessionId = useRef<string | null>(chatSessionId);
  const previousAgentId = useRef<number | undefined>(agentId);

  useEffect(() => {
    const previousId = previousChatSessionId.current;
    previousChatSessionId.current = chatSessionId;
    if (previousId !== null && previousId !== chatSessionId) {
      setDeepResearchEnabled(false);
    }
  }, [chatSessionId]);

  useEffect(() => {
    if (agentId === undefined) return;
    const previousId = previousAgentId.current;
    previousAgentId.current = agentId;
    if (previousId !== undefined && previousId !== agentId) {
      setDeepResearchEnabled(false);
    }
  }, [agentId]);

  const toggleDeepResearch = useCallback(
    () => setDeepResearchEnabled((enabled) => !enabled),
    [],
  );

  return { deepResearchEnabled, toggleDeepResearch };
}
