"use client";

import { useParams, usePathname } from "@opal/navigation";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import CreateAgentPage from "@/sections/agents/CreateAgentPage";

export default function CustomizeAgentsPage() {
  const pathname = usePathname();
  const params = useParams<{ id?: string }>();

  const openId = Number(params.id);
  if (pathname.endsWith("/new")) return <CreateAgentPage />;
  if (params.id) return <CustomizeAgentPage key={openId} agentId={openId} />;
  return null;
}
