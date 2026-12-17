"use client";

import { ProjectsProvider } from "@/lib/projects/providers";
import AppSidebar from "@/sections/sidebar/AppSidebar";

interface WindowSidebarProps {
  /**
   * The sidebar needs the projects. Set this where no `ProjectsProvider` is
   * above, as in the admin panel.
   */
  provideProjects?: boolean;
}

/**
 * The rail and the sidebar, for the app's chrome and the admin panel's. Both
 * mount the same one, so the sidebar follows a click at once and the rail's
 * buttons stay the same elements when the window changes.
 */
export default function WindowSidebar({
  provideProjects = false,
}: WindowSidebarProps) {
  if (provideProjects) {
    return (
      <ProjectsProvider>
        <AppSidebar />
      </ProjectsProvider>
    );
  }
  return <AppSidebar />;
}
