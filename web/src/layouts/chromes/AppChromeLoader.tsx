"use client";

import { PageLoader } from "@opal/loaders";
import { useUrlPathname } from "@opal/navigation";
import { AdminChromeLoader } from "@/layouts/chromes/AdminChromeLoader";
import { useShownAppPosition } from "@/lib/navigation/hooks";
import AgentsCatalogLoading from "@/views/AgentsCatalogPage/loading";
import AgentEditorLoading from "@/views/AgentEditorPage/loading";
import SettingsPagesLoading from "@/views/settings/loading";

/**
 * The loading screen of the URL's page: `AppChrome`'s `PendingRoute` loader,
 * and /app's `loading.tsx`. `go` writes the URL first, so it names the page
 * being loaded, and the loader reads it as `go` wrote it. An admin page gets
 * the admin chrome's loader, so its header shows before the chrome changes. A personal settings page keeps the header that all of them
 * have. A view of /app (a chat, an agent, a project, a new session) is
 * blank until it mounts and shows its own state. Other pages without a loader
 * of their own get the page loader.
 */
export function AppChromeLoader() {
  const position = useShownAppPosition();
  const pathname = useUrlPathname();
  if (pathname.startsWith("/admin/") || pathname.startsWith("/ee/admin/"))
    return <AdminChromeLoader />;
  if (pathname === "/app/agents") return <AgentsCatalogLoading />;
  if (pathname.startsWith("/app/agents/")) return <AgentEditorLoading />;
  if (pathname === "/app/settings" || pathname.startsWith("/app/settings/"))
    return <SettingsPagesLoading />;
  if (
    position.isChat() ||
    position.isNewSession() ||
    position.isAgent() ||
    position.isProject()
  ) {
    return <div />;
  }
  return <PageLoader />;
}
