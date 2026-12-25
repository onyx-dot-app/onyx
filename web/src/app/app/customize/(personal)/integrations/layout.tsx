import type { ReactNode } from "react";
import CustomizeIntegrationsPage from "@/sections/customize/CustomizeIntegrationsPage";

// The page renders the list or one subpage from the path. It stays mounted,
// so its search and data stay across subpages.
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <CustomizeIntegrationsPage />
    </>
  );
}
