import type { ReactNode } from "react";
import IntegrationsPage from "@/sections/integrations/IntegrationsPage";

interface LayoutProps {
  children: ReactNode;
}

// The page renders the list or one subpage from the path; it stays
// mounted, so its search and data stay across subpages.
export default function Layout({ children }: LayoutProps) {
  return (
    <>
      {children}
      <IntegrationsPage />
    </>
  );
}
