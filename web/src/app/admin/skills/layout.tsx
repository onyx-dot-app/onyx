import type { ReactNode } from "react";
import AdminSkillsPage from "@/views/SkillsPage";

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <AdminSkillsPage />
    </>
  );
}
