"use client";

import type { Route } from "next";
import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts, useSidebarState } from "@opal/layouts";
import { isPlainClick, type LinkProps, useNavigation } from "@opal/navigation";
import {
  SvgClock,
  SvgBubbleText,
  SvgOnyxOctagon,
  SvgSettings,
  SvgSliders,
} from "@opal/icons";
import type { IconProps } from "@opal/types";
import { AccountPopover, SidebarLogoMark } from "@/lib/app/components";
import { useAppPosition } from "@/lib/navigation/hooks";
import { getFirstPermittedAdminRoute } from "@/lib/permissions/utils";
import { CUSTOMIZE_PATH } from "@/lib/customize/paths";
import { useUnviewedChatScheduledTaskCount } from "@/lib/scheduledTasks/hooks";
import { SCHEDULED_TASKS_PATH } from "@/lib/scheduledTasks/paths";
import UnseenMarker from "@/refresh-components/UnseenMarker";
import { type SidebarWindow } from "@/lib/sidebar/utils";
import { useSidebarWindow, useWindowPlaces } from "@/lib/sidebar/hooks";
import { useUser } from "@/providers/UserProvider";

const RAIL_LOGO_SIZE_PX = 28;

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

interface AppRailProps {
  /** Opens the Craft intro from the account menu, where Craft is enabled. */
  onShowBuildIntro?: () => void;
}

/** The app's window rail: Chats, Agents, Scheduled and Customize, then
 * admin and account. */
export default function AppRail({ onShowBuildIntro }: AppRailProps) {
  const t = useTranslations("sidebar");
  const navigation = useNavigation();
  const appPosition = useAppPosition();
  const activeWindow = useSidebarWindow();
  const { hasAdminAccess, adminCapabilities } = useUser();
  const newSession = appPosition.linkToNewSession();
  const unviewedTaskCount = useUnviewedChatScheduledTaskCount();
  const places = useWindowPlaces();
  // Folded, hovering a window's tab shows its sidebar, and clicking it opens
  // the sidebar.
  const { folded, setFolded } = useSidebarState();
  // A window's tab returns to the page the user last had in it. The tab of
  // the window shown goes to the window's home (Chats: a new session); while
  // folded, it only opens the sidebar. A modified click is the browser's (a
  // new tab) and leaves this tab as it is.
  const tab = (home: LinkProps, windowName: SidebarWindow): LinkProps => {
    const place = places[windowName];
    const link =
      activeWindow === windowName || !place
        ? home
        : // SAFETY: a place is a page of this app the user had open.
          navigation.linkTo(place as Route, { scroll: false });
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

  return (
    <SidebarLayouts.Rail
      logo={<SidebarLogoMark size={RAIL_LOGO_SIZE_PX} />}
      footer={
        <>
          {hasAdminAccess && (
            <div data-testid="AppRail/admin">
              <SidebarTab
                icon={SvgSettings}
                {...tab(
                  navigation.linkTo(
                    // SAFETY: the first permitted admin route is a page of this app.
                    getFirstPermittedAdminRoute(adminCapabilities) as Route,
                    { scroll: false }
                  ),
                  "admin"
                )}
                selected={activeWindow === "admin"}
              >
                {t("appSidebar.adminPanel.label")}
              </SidebarTab>
            </div>
          )}
          <AccountPopover onShowBuildIntro={onShowBuildIntro} />
        </>
      }
    >
      <SidebarLayouts.RailPeek peekKey="chat" data-testid="AppRail/chat">
        <SidebarTab
          icon={SvgBubbleText}
          {...tab(newSession, "chat")}
          selected={activeWindow === "chat"}
        >
          {t("appRail.chat.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
      <SidebarLayouts.RailPeek peekKey="agents" data-testid="AppRail/agents">
        <SidebarTab
          icon={SvgOnyxOctagon}
          {...tab(
            navigation.linkTo("/app/agents", { scroll: false }),
            "agents"
          )}
          selected={activeWindow === "agents"}
        >
          {t("appRail.agents.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
      <SidebarLayouts.RailPeek
        peekKey="scheduled"
        data-testid="AppRail/scheduled"
      >
        <SidebarTab
          icon={unviewedTaskCount > 0 ? ScheduledUnseenIcon : SvgClock}
          {...tab(
            navigation.linkTo(SCHEDULED_TASKS_PATH, { scroll: false }),
            "scheduled"
          )}
          selected={activeWindow === "scheduled"}
        >
          {t("appRail.scheduled.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
      <SidebarLayouts.RailPeek
        peekKey="customize"
        data-testid="AppRail/customize"
      >
        <SidebarTab
          icon={SvgSliders}
          {...tab(
            navigation.linkTo(CUSTOMIZE_PATH, { scroll: false }),
            "customize"
          )}
          selected={activeWindow === "customize"}
        >
          {t("appSidebar.customize.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
    </SidebarLayouts.Rail>
  );
}
