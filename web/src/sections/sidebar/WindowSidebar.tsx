"use client";

import { useSidebarWindow } from "@/lib/sidebar/hooks";
import { ProjectsProvider } from "@/lib/projects/providers";
import AdminSidebar from "@/sections/sidebar/AdminSidebar";
import AppSidebar from "@/sections/sidebar/AppSidebar";

interface WindowSidebarProps {
  /**
   * The app sidebar needs the projects. Set this where no `ProjectsProvider`
   * is above, as in the admin panel.
   */
  provideProjects?: boolean;
}

/**
 * The sidebar of the rail window that the URL names. The app and the admin
 * panel have a chrome each, and the next chrome mounts only when its route
 * renders. Each mounts this, so the sidebar follows a click at once.
 */
export default function WindowSidebar({
  provideProjects = false,
}: WindowSidebarProps) {
  const admin = useSidebarWindow() === "admin";
  if (admin) return <AdminSidebar />;
  if (provideProjects) {
    return (
      <ProjectsProvider>
        <AppSidebar />
      </ProjectsProvider>
    );
  }
  return <AppSidebar />;
}
