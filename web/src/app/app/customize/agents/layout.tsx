import type { ReactNode } from "react";
import CustomizeAgentsPage from "@/sections/customize/CustomizeAgentsPage";

// The page renders the list, an agent or the editor from the path. It stays
// mounted, so its search and data stay across subpages.
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <CustomizeAgentsPage />
    </>
  );
}
