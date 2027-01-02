import type { ReactNode } from "react";
import AdminAgentsPage from "@/views/AdminAgentsPage";

// The page renders the list or one agent's page from the path. It stays
// mounted, so its search and filters stay across agent pages.
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <AdminAgentsPage />
    </>
  );
}
