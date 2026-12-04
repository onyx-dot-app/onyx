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

  // Call hook unconditionally (passes null when ID is invalid)
  const { agent, isLoading, refresh } = useAgent(
    isNaN(agentId) ? null : agentId
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- router redirect home when the URL id is invalid or loading finds no agent
  useEffect(() => {
    if (isNaN(agentId) || (!isLoading && !agent)) {
      navigation.go("/app");
    }
  }, [agentId, isLoading, agent, navigation]);

  // The editor's loader while the agent loads or the page redirects.
  if (isLoading || !agent) return <AgentEditorLoading />;

  return <AgentEditorPage agent={agent} refreshAgent={refresh} />;
}
