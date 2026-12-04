import type { ReactNode } from "react";
import CustomizePluginsPage from "@/sections/customize/CustomizePluginsPage";

// The page renders the list or one subpage from the path. It stays mounted,
// so its search and data stay across subpages.
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <CustomizePluginsPage />
    </>
  );
}
