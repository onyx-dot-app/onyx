"use client";

import { useTranslations } from "next-intl";
import { Section, SettingsLayouts } from "@opal/layouts";
import { ChatInputLoader } from "@opal/loaders";
import { ADMIN_ROUTES, type AdminRouteEntry } from "@/lib/admin-routes";
import { useAdminRouteFrame, useAdminRouteTitle } from "@/lib/adminNavLabels";

/** The automations list while its route loads. */
export function AutomationsLoading() {
  const t = useTranslations("scheduledTasks");
  return <SettingsLayouts.Loading width="lg" title={t("home.title")} />;
}

const CUSTOMIZE_ROUTES: Record<string, AdminRouteEntry> = {
  "/app/customize/skills": ADMIN_ROUTES.SKILLS,
  "/app/customize/integrations": ADMIN_ROUTES.INTEGRATIONS,
  "/app/customize/plugins": ADMIN_ROUTES.PLUGINS,
};

/** Whether `pathname` is a Customize list, which has a loader here. */
export function isCustomizeList(pathname: string): boolean {
  return pathname in CUSTOMIZE_ROUTES;
}

/**
 * A Customize list (skills, integrations, plugins) while its route loads. The
 * admin panel shows the same lists, so the header comes from the same place.
 */
export function CustomizeListLoading({ pathname }: { pathname: string }) {
  const adminRouteTitle = useAdminRouteTitle();
  const adminRouteFrame = useAdminRouteFrame();
  const route = CUSTOMIZE_ROUTES[pathname];
  if (!route) return null;
  const frame = adminRouteFrame(route);
  return (
    <SettingsLayouts.Loading
      width="lg"
      icon={route.icon}
      title={adminRouteTitle(route)}
      description={frame.description}
    />
  );
}

/**
 * The chat page while the app's chrome loads, as from the admin panel: the
 * input bar's block where the page will have it. In a chat it is at the
 * bottom; in the other views it is at the centre.
 */
export function ChatFrameLoading({ atBottom }: { atBottom: boolean }) {
  return (
    <Section
      height="full"
      alignItems="center"
      justifyContent={atBottom ? "end" : "center"}
      padding={atBottom ? [0, 0, 11, 0] : [2, 0, 0, 0]}
    >
      <div className="w-(--app-page-main-content-width) max-w-full">
        <ChatInputLoader />
      </div>
    </Section>
  );
}
