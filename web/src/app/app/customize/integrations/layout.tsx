import type { ReactNode } from "react";
import CustomizeIntegrationsPage from "@/sections/customize/CustomizeIntegrationsPage";

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <CustomizeIntegrationsPage />
    </>
  );
}
