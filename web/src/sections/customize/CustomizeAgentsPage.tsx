"use client";

import { usePathname } from "@opal/navigation";
import CreateAgentPage from "@/sections/agents/CreateAgentPage";

export default function CustomizeAgentsPage() {
  const pathname = usePathname();
  if (pathname.endsWith("/new")) return <CreateAgentPage />;
  return null;
}
