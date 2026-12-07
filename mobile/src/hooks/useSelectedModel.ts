import { useCallback, useEffect, useRef, useState } from "react";

import type { ModelOption } from "@/chat/models";

interface UseSelectedModelArgs {
  chatSessionId: string | null;
  agentId: number | undefined;
  projectId: number | null;
}

export interface SelectedModel {
  selectedModel: ModelOption | null;
  selectModel: (model: ModelOption | null) => void;
}

export function useSelectedModel({
  chatSessionId,
  agentId,
  projectId,
}: UseSelectedModelArgs): SelectedModel {
  const [selectedModel, setSelectedModel] = useState<ModelOption | null>(null);
  const previousChatSessionId = useRef<string | null>(chatSessionId);
  const previousAgentId = useRef<number | undefined>(agentId);
  const previousProjectId = useRef<number | null>(projectId);

  useEffect(() => {
    const previousId = previousChatSessionId.current;
    previousChatSessionId.current = chatSessionId;
    if (previousId !== null && previousId !== chatSessionId) {
      setSelectedModel(null);
    }
  }, [chatSessionId]);

  useEffect(() => {
    if (agentId === undefined) return;
    const previousId = previousAgentId.current;
    previousAgentId.current = agentId;
    if (previousId !== undefined && previousId !== agentId) {
      setSelectedModel(null);
    }
  }, [agentId]);

  useEffect(() => {
    const previousId = previousProjectId.current;
    previousProjectId.current = projectId;
    if (previousId !== projectId) setSelectedModel(null);
  }, [projectId]);

  const selectModel = useCallback(
    (model: ModelOption | null) => setSelectedModel(model),
    [],
  );

  return { selectedModel, selectModel };
}
