"use client";

import { Button, InputDateRangePicker, Tabs } from "@opal/components";
import { SettingsLayouts } from "@opal/layouts";
import { GridSearchInputFrame } from "@/lib/common/components";
import { PageLoader } from "@opal/loaders";
import { usePathname } from "@opal/navigation";
import { matchAdminRoute } from "@/lib/admin-routes";
import { useAdminRouteFrame, useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useTimeRange } from "@/lib/usage/hooks";

/** The page's date range picker with its first range, disabled until the page loads. */
function LoadingDateRange() {
  const [timeRange] = useTimeRange();
  return (
    <InputDateRangePicker
      value={timeRange}
      onValueChange={() => {}}
      size="sm"
      disabled
    />
  );
}

/**
 * The loading screen of the URL's admin page. `go` writes the URL first, so it names the page being loaded. A
 * page with an entry in `ADMIN_ROUTES` shows its header at once, over the
 * page loader, as the page will show it (`useAdminRouteFrame`). A sub-page has its own title, which only the page knows, so it
 * gets the page loader alone. `AppChromeLoader` renders this for an admin
 * URL, from either chrome.
 */
export function AdminChromeLoader() {
  // The route table holds /admin/... paths; /ee/admin/... is the same page.
  const urlPathname = usePathname();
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
      // The page's own buttons, disabled until the page loads, and its
      // search field with no behavior.
      actions={[
        ...(frame.actions ?? []).map((action) => (
          <Button
            key={action.label}
            icon={action.icon}
            prominence={action.prominence}
            disabled
          >
            {action.label}
          </Button>
        )),
        ...(frame.dateRange ? [<LoadingDateRange key="date-range" />] : []),
      ]}
    >
      {/* No change handler: the tabs show the page's selection and do nothing. */}
      {frame.tabs && (
        <Tabs variant="contained" value={frame.tabs.value}>
          <Tabs.List>
            {frame.tabs.items.map((item) => (
              <Tabs.Trigger key={item.value} value={item.value}>
                {item.label}
              </Tabs.Trigger>
            ))}
          </Tabs.List>
        </Tabs>
      )}
      {frame.searchItem !== undefined && (
        <GridSearchInputFrame item={frame.searchItem} />
      )}
    </SettingsLayouts.Loading>
  );
}
