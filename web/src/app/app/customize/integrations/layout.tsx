import type { ReactNode } from "react";
import CustomizeIntegrationsPage from "@/sections/customize/CustomizeIntegrationsPage";

interface LayoutProps {
  children: ReactNode;
}

// The list stays mounted while the panel of an integration opens beside it.
export default function Layout({ children }: LayoutProps) {
  return (
    <>
      {children}
      <CustomizeIntegrationsPage />
    </>
  );
}
