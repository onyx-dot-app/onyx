"use client";

import { SettingsLayouts } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import { useUrlPathname } from "@opal/navigation";
import { matchAdminRoute } from "@/lib/admin-routes";
import { useAdminRouteFrame, useAdminRouteTitle } from "@/lib/adminNavLabels";

/**
 * The loading screen of the URL's admin page. `go` writes the URL first, so it names the page being loaded. A
 * page with an entry in `ADMIN_ROUTES` shows its header at once, over the
 * page loader, as the page will show it (`useAdminRouteFrame`). A sub-page has its own title, which only the page knows, so it
 * gets the page loader alone. `AppChromeLoader` renders this for an admin
 * URL, from either chrome.
 */
export function AdminChromeLoader() {
  // The route table holds /admin/... paths; /ee/admin/... is the same page.
  const urlPathname = useUrlPathname();
  const pathname = urlPathname.startsWith("/ee/admin")
    ? urlPathname.slice("/ee".length)
    : urlPathname;
  const adminRouteTitle = useAdminRouteTitle();
  const adminRouteFrame = useAdminRouteFrame();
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
