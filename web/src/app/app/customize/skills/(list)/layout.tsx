import type { ReactNode } from "react";
import CustomizeSkillsPage from "@/sections/customize/CustomizeSkillsPage";

interface LayoutProps {
  children: ReactNode;
}

// The page renders the catalog or one subpage from the path; it stays
// mounted, so its search and data stay across subpages.
export default function Layout({ children }: LayoutProps) {
  return (
    <>
      {children}
      <CustomizeSkillsPage />
    </>
  );
}
