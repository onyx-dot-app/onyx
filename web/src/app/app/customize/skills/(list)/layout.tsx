import type { ReactNode } from "react";
import CustomizeSkillsPage from "@/sections/customize/CustomizeSkillsPage";

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <CustomizeSkillsPage />
    </>
  );
}
