import type { ReactNode } from "react";
import CustomizePluginsPage from "@/sections/customize/CustomizePluginsPage";

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <CustomizePluginsPage />
    </>
  );
}
