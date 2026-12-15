import type { ReactNode } from "react";
import CustomizeSkillsPage from "@/sections/customize/CustomizeSkillsPage";

// The page renders the list or one subpage from the path. It stays mounted,
// so its search and data stay across subpages.
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <CustomizeSkillsPage />
    </>
  );
}
