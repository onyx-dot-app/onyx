"use client";

import { SettingsLayouts } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import { useUrlPathname } from "@opal/navigation";
import { matchAdminRoute } from "@/lib/admin-routes";
import SettingsPagesLoading from "@/views/settings/loading";
import { useAdminRouteFrame, useAdminRouteTitle } from "@/lib/adminNavLabels";

/**
 * The loading screen of the URL's admin page: `AdminChrome`'s `PendingRoute`
 * loader. `go` writes the URL first, so it names the page being loaded. A
 * page with an entry in `ADMIN_ROUTES` shows its header at once, over the
 * page loader, as the page will show it (`useAdminRouteFrame`). A sub-page has its own title, which only the page knows, so it
 * gets the page loader alone. A personal settings page, reached from here,
 * gets its own header.
 */
export function AdminChromeLoader() {
  const pathname = useUrlPathname();
  const adminRouteTitle = useAdminRouteTitle();
  const adminRouteFrame = useAdminRouteFrame();
  if (pathname === "/app/settings" || pathname.startsWith("/app/settings/"))
    return <SettingsPagesLoading />;
  const route = matchAdminRoute(pathname);
  if (!route || route.path !== pathname) return <PageLoader />;
  const frame = adminRouteFrame(route);
  return (
    <SettingsLayouts.Loading
      icon={route.icon}
      title={frame.title ?? adminRouteTitle(route)}
      description={frame.description}
      divider={frame.divider}
      width={frame.width}
      headerWidth={frame.headerWidth}
    />
  );
}
