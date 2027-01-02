import type { ReactNode } from "react";
import AdminSkillsPage from "@/views/SkillsPage";

// The page renders the list or one subpage from the path. It stays mounted,
// so its search and data stay across subpages.
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <AdminSkillsPage />
    </>
  );
}
