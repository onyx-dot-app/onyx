"use client";

import { useEffect } from "react";
import { useNavigation } from "@opal/navigation";

import { agentEditHref, type CustomizePanel } from "@/lib/customize/paths";

/** An old link to an agent's editor page: the agent's page has the editor
 * now, in each tab, so the link opens the Overview tab's editor. A user who
 * cannot edit the agent sees the page, and an id that is not a number shows
 * that the agent is not found. */
export default function AgentEditRedirect({
  agentId,
  panel,
}: {
  agentId: number;
  panel: CustomizePanel;
}) {
  const navigation = useNavigation();
  useEffect(() => {
    navigation.go(agentEditHref(agentId, panel), { replace: true });
  }, [agentId, navigation, panel]);
  return null;
}
