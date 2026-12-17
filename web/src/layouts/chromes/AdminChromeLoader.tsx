"use client";

import { SettingsLayouts } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import { useUrlPathname } from "@opal/navigation";
import { matchAdminRoute } from "@/lib/admin-routes";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";

/**
 * The loading screen of the URL's admin page: `AdminChrome`'s `PendingRoute`
 * loader. `go` writes the URL first, so it names the page being loaded. A
 * page with an entry in `ADMIN_ROUTES` shows its header at once, over the
 * page loader. A sub-page has its own title, which only the page knows, so it
 * gets the page loader alone.
 */
export function AdminChromeLoader() {
  const pathname = useUrlPathname();
  const adminRouteTitle = useAdminRouteTitle();
  const route = matchAdminRoute(pathname);
  if (!route || route.path !== pathname) return <PageLoader />;
  return (
    <SettingsLayouts.Loading icon={route.icon} title={adminRouteTitle(route)} />
  );
}
