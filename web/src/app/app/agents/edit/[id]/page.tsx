"use client";

import { useNavigation } from "@opal/navigation";
import { use, useEffect } from "react";
import { useAgent } from "@/lib/agents/hooks";
import AgentEditorPage from "@/views/AgentEditorPage/page";
import AgentEditorLoading from "@/views/AgentEditorPage/loading";

export interface PageProps {
  params: Promise<{ id: string }>;
}

export default function Page(props: PageProps) {
  const navigation = useNavigation();
  const { id } = use(props.params);
  const agentId = parseInt(id);

  const { agent, isLoading, refresh } = useAgent(
    isNaN(agentId) ? null : agentId
  );

  useEffect(() => {
    if (isNaN(agentId)) {
      navigation.go("/app");
    }
  }, [agentId, navigation]);

  // Redirect to home if agent not found after loading completes
  useEffect(() => {
    if (!isLoading && !agent) {
      navigation.go("/app");
    }
  }, [isLoading, agent, navigation]);

  if (isLoading || !agent) return <AgentEditorLoading />;

  return <AgentEditorPage agent={agent} refreshAgent={refresh} />;
}
