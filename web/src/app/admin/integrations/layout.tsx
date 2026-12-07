import type { ReactNode } from "react";
import IntegrationsPage from "@/sections/integrations/IntegrationsPage";

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <IntegrationsPage />
    </>
  );
}
