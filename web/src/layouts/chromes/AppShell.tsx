"use client";

import { usePathname } from "@opal/navigation";
import { RootLayout } from "@opal/layouts";
import { hasSidebar, sidebarWindow } from "@/lib/sidebar/utils";
import { ProjectsProvider } from "@/lib/projects/providers";
import RequiredIntegrationGate from "@/sections/integrations/RequiredIntegrationGate";
import AppSidebar from "@/sections/sidebar/AppSidebar";

export interface AppShellProps {
  children: React.ReactNode;
}

/**
 * The rail and the sidebar beside a page of the app or of the admin panel.
 * The root layout mounts it above both, so the two chromes share one rail and
 * one sidebar: each stays mounted when the user goes from one to the other.
 * It follows the rendered route, so a page outside both, such as the login
 * page, never has the sidebar beside it.
 */
export default function AppShell({ children }: AppShellProps) {
  const pathname = usePathname();
  if (!hasSidebar(pathname)) return children;
  return (
    <ProjectsProvider>
      <RequiredIntegrationGate enabled={sidebarWindow(pathname) !== "admin"}>
        <RootLayout.Root>
          <AppSidebar />
          {children}
        </RootLayout.Root>
      </RequiredIntegrationGate>
    </ProjectsProvider>
  );
}
