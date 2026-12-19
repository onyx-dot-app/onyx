"use client";

// oxlint-disable-next-line no-restricted-imports -- the shell decides what is mounted for the rendered route
import { RouteUrl, useRoutePathname } from "@opal/navigation";
import { RootLayout } from "@opal/layouts";
import { hasSidebar, sidebarWindow } from "@/lib/sidebar/utils";
import { ProjectsProvider } from "@/lib/projects/providers";
import RequiredIntegrationGate from "@/sections/integrations/RequiredIntegrationGate";
import AppSidebar from "@/sections/sidebar/AppSidebar";
import { LibraryUploadsProvider } from "@/sections/library/useLibraryUploads";

export interface AppShellProps {
  children: React.ReactNode;
}

/**
 * The rail and the sidebar beside a page of the app or of the admin panel.
 * The root layout mounts it above both, so the two chromes share one rail and
 * one sidebar: each stays mounted when the user goes from one to the other.
 * It follows the rendered route, so a page outside both, such as the login
 * page, never has the sidebar beside it. Such a page has nothing that follows
 * a click, so it also keeps its route's URL until the next page replaces it.
 */
export default function AppShell({ children }: AppShellProps) {
  // The rendered route decides what is mounted. The URL is ahead of it after
  // a click.
  const pathname = useRoutePathname();
  if (!hasSidebar(pathname)) return <RouteUrl>{children}</RouteUrl>;
  return (
    <ProjectsProvider>
      <RequiredIntegrationGate enabled={sidebarWindow(pathname) !== "admin"}>
        {/* Uploads outlive a page change. */}
        <LibraryUploadsProvider>
          <RootLayout.Root>
            <AppSidebar />
            {children}
          </RootLayout.Root>
        </LibraryUploadsProvider>
      </RequiredIntegrationGate>
    </ProjectsProvider>
  );
}
