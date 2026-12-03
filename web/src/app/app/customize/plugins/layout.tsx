import type { ReactNode } from "react";
import CustomizePluginsPage from "@/sections/customize/CustomizePluginsPage";

interface LayoutProps {
  children: ReactNode;
}

// The page renders the catalog or one subpage from the path; it stays
// mounted, so its search and data stay across subpages.
export default function Layout({ children }: LayoutProps) {
  return (
    <>
      {children}
      <CustomizePluginsPage />
    </>
  );
}
