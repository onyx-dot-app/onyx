"use client";

import { useEffect } from "react";
import { useNavigation } from "@opal/navigation";
import { useAgent } from "@/lib/agents/hooks";
import { usePanel } from "@/lib/customize/hooks";
import { customizeListPath } from "@/sections/customize/useListCrumb";
import AgentEditorPage from "@/views/AgentEditorPage/page";
import AgentEditorLoading from "@/views/AgentEditorPage/loading";

interface EditAgentPageProps {
  agentId: number;
}

/** The editor of an existing agent, under the agents list of the panel that
 * the page sits in. An agent that does not load sends the user to the list. */
export default function EditAgentPage({ agentId }: EditAgentPageProps) {
  const navigation = useNavigation();
  const listPath = customizeListPath("agents", usePanel());
  const { agent, isLoading, refresh } = useAgent(agentId);
  useEffect(() => {
    if (!isLoading && !agent) navigation.go(listPath);
  }, [isLoading, agent, navigation, listPath]);
  if (!agent) return <AgentEditorLoading />;
  return <AgentEditorPage agent={agent} refreshAgent={refresh} />;
}
