"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts, useSidebarState } from "@opal/layouts";
import { isPlainClick, type LinkProps } from "@opal/navigation";
import {
  SvgClock,
  SvgBubbleText,
  SvgFolder,
  SvgOnyxOctagon,
  SvgSettings,
  SvgActions,
} from "@opal/icons";
import type { IconProps } from "@opal/types";
import { AccountPopover, SidebarLogoMark } from "@/lib/app/components";
import { useUnviewedChatScheduledTaskCount } from "@/lib/scheduledTasks/hooks";
import UnseenMarker from "@/refresh-components/UnseenMarker";
import { type SidebarWindow } from "@/lib/sidebar/utils";
import {
  useRailLink,
  useRecordWindowPlace,
  useSidebarWindow,
} from "@/lib/sidebar/hooks";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import GettingStartedRailTab from "@/sections/playground-onboarding/GettingStartedRailTab";

const RAIL_LOGO_SIZE_PX = 24;

/** The clock with a dot for unseen results; the rail shows icons only. */
function ScheduledUnseenIcon(props: IconProps) {
  const t = useTranslations("scheduledTasks");
  return (
    <span className="relative inline-block">
      <SvgClock {...props} />
      <UnseenMarker
        label={t("unviewedResults")}
        className="absolute -top-0.5 -end-0.5"
      />
    </span>
  );
}

/** The app's window rail: Chats, Agents, Scheduled, Library (when the
 * deployment has it) and Customize, then admin and account. */
export default function AppRail() {
  const t = useTranslations("sidebar");
  const activeWindow = useSidebarWindow();
  const { hasAdminAccess, user } = useUser();
  // Customize holds the user's own settings; an anonymous user has none.
  const anonymous = !!user?.is_anonymous_user;
  const { library_enabled: libraryEnabled } = useSettings();
  const railLink = useRailLink();
  useRecordWindowPlace();
  const unviewedTaskCount = useUnviewedChatScheduledTaskCount();
  // Folded, hovering the rail shows the shown window's sidebar. Another
  // window's tab only shows its tooltip; clicking opens the sidebar.
  const { folded, setFolded } = useSidebarState();
  // A window's tab returns to the page the user last had in it. The tab of
  // the window shown goes to the window's home (Chats: a new session); while
  // folded, it only opens the sidebar. A modified click is the browser's (a
  // new tab) and leaves this tab as it is.
  const tab = (windowName: SidebarWindow): LinkProps => {
    const link = railLink(windowName);
    return {
      ...link,
      onClick: (event) => {
        if (!isPlainClick(event)) return;
        setFolded(false);
        if (activeWindow === windowName && folded) {
          event.preventDefault();
          return;
        }
        link.onClick(event);
      },
    };
  };

  // Only the shown window's tab peeks, and it peeks that window's sidebar.
  // Each tab has the same wrapper, so a change of window does not mount the
  // tabs again.
  const peekTab = (windowName: SidebarWindow, child: ReactNode) => (
    <SidebarLayouts.RailPeek
      peekKey={windowName}
      disabled={windowName !== activeWindow}
      data-testid={`AppRail/${windowName}`}
    >
      {child}
    </SidebarLayouts.RailPeek>
  );

  return (
    <SidebarLayouts.Rail
      logo={<SidebarLogoMark size={RAIL_LOGO_SIZE_PX} />}
      peekKey={activeWindow}
      footer={
        <>
          <GettingStartedRailTab chatLink={tab("chat")} />
          {hasAdminAccess &&
            peekTab(
              "admin",
              <SidebarTab
                icon={SvgSettings}
                {...tab("admin")}
                selected={activeWindow === "admin"}
              >
                {t("appSidebar.adminPanel.label")}
              </SidebarTab>
            )}
          <AccountPopover />
        </>
      }
    >
      {peekTab(
        "chat",
        <SidebarTab
          icon={SvgBubbleText}
          {...tab("chat")}
          selected={activeWindow === "chat"}
        >
          {t("appRail.chat.label")}
        </SidebarTab>
      )}
      {peekTab(
        "agents",
        <SidebarTab
          icon={SvgOnyxOctagon}
          {...tab("agents")}
          selected={activeWindow === "agents"}
        >
          {t("appRail.agents.label")}
        </SidebarTab>
      )}
      {peekTab(
        "scheduled",
        <SidebarTab
          icon={unviewedTaskCount > 0 ? ScheduledUnseenIcon : SvgClock}
          {...tab("scheduled")}
          selected={activeWindow === "scheduled"}
        >
          {t("appRail.scheduled.label")}
        </SidebarTab>
      )}
      {libraryEnabled &&
        !anonymous &&
        peekTab(
          "library",
          <SidebarTab
            icon={SvgFolder}
            {...tab("library")}
            selected={activeWindow === "library"}
          >
            {t("appRail.library.label")}
          </SidebarTab>
        )}
      {!anonymous &&
        peekTab(
          "customize",
          <SidebarTab
            icon={SvgActions}
            {...tab("customize")}
            selected={activeWindow === "customize"}
          >
            {t("appSidebar.customize.label")}
          </SidebarTab>
        )}
    </SidebarLayouts.Rail>
  );
}
