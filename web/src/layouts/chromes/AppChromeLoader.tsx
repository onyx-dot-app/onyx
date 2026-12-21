"use client";

import { PageLoader } from "@opal/loaders";
import { LIBRARY_PATH } from "@/lib/library/paths";
import { LibraryRouteLoading } from "@/sections/library/LibraryShell";
import { usePathname } from "@opal/navigation";
import { AdminChromeLoader } from "@/layouts/chromes/AdminChromeLoader";
import {
  AutomationsLoading,
  ChatFrameLoading,
  CustomizeListLoading,
  customizeListTab,
} from "@/layouts/chromes/AppPagesLoading";
import { useAppPosition } from "@/lib/navigation/hooks";
import AgentsCatalogLoading from "@/views/AgentsCatalogPage/loading";
import AgentEditorLoading from "@/views/AgentEditorPage/loading";
import SettingsPagesLoading from "@/views/settings/loading";

/**
 * The loading screen of the URL's page: the `PendingRoute` loader of
 * `AppChrome` and of `AdminChrome`, and /app's `loading.tsx`. `go` writes the URL first, so it names the page
 * being loaded, and the loader reads it as `go` wrote it. An admin page gets
 * the admin loader, so its header shows before the chrome changes. A personal
 * settings page keeps the header that all of them have. The agents catalog,
 * the automations list and the Customize lists show their own header. A view of /app (a chat, an agent, a project, a new session) is
 * blank until it mounts and shows its own state. Other pages without a loader
 * of their own get the page loader.
 */
interface AppChromeLoaderProps {
  /**
   * Show the input bar's block for a view of /app. For a chrome that does not
   * hold the chat page: `AppChrome` holds it, mounted, and shows it itself.
   */
  chatFrame?: boolean;
}

export function AppChromeLoader({ chatFrame = false }: AppChromeLoaderProps) {
  const position = useAppPosition();
  const pathname = usePathname();
  if (pathname.startsWith("/admin/") || pathname.startsWith("/ee/admin/"))
    return <AdminChromeLoader />;
  if (pathname === "/app/agents") return <AgentsCatalogLoading />;
  if (pathname.startsWith("/app/agents/")) return <AgentEditorLoading />;
  if (pathname === "/app/settings" || pathname.startsWith("/app/settings/"))
    return <SettingsPagesLoading />;
  if (pathname === "/app/automations") return <AutomationsLoading />;
  if (pathname === LIBRARY_PATH || pathname.startsWith(`${LIBRARY_PATH}/`))
    return <LibraryRouteLoading />;
  const customizeTab = customizeListTab(pathname);
  if (customizeTab) return <CustomizeListLoading tab={customizeTab} />;
  if (
    position.isChat() ||
    position.isNewSession() ||
    position.isAgent() ||
    position.isProject()
  ) {
    return chatFrame ? (
      <ChatFrameLoading atBottom={position.isChat()} />
    ) : (
      <div />
    );
  }
  return <PageLoader />;
}
