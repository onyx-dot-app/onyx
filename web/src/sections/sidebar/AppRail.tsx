"use client";

import type { Route } from "next";
import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts, useSidebarState } from "@opal/layouts";
import { isPlainClick, useNavigation, usePathname } from "@opal/navigation";
import {
  SvgClock,
  SvgHome,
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
import { sidebarWindow, type SidebarWindow } from "@/lib/sidebar/utils";
import { useUser } from "@/providers/UserProvider";
import { useChatShortcutActions } from "@/lib/shortcuts/hooks";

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

/** The app's window rail: Home (chat), Agents, Scheduled and Customize, then
 * admin and account. */
export default function AppRail({ onShowBuildIntro }: AppRailProps) {
  const t = useTranslations("sidebar");
  const navigation = useNavigation();
  const appPosition = useAppPosition();
  const activeWindow = sidebarWindow(usePathname());
  const { hasAdminAccess, adminCapabilities } = useUser();
  const newSession = appPosition.linkToNewSession();
  const { resetNewSession } = useChatShortcutActions();
  const unviewedTaskCount = useUnviewedChatScheduledTaskCount();
  // Folded, hovering a window's tab shows its sidebar, and clicking it opens
  // the sidebar.
  const { folded, setFolded } = useSidebarState();
  // A plain click opens the sidebar; a modified click is the browser's (a
  // new tab) and leaves this tab as it is. Folded, a plain click on the
  // window already shown only opens its sidebar, so the page stays.
  const opening = <
    T extends {
      onClick?: (event: React.MouseEvent<HTMLAnchorElement>) => void;
    },
  >(
    link: T,
    window: SidebarWindow
  ): T => ({
    ...link,
    onClick: (event: React.MouseEvent<HTMLAnchorElement>) => {
      if (!isPlainClick(event)) return;
      setFolded(false);
      if (folded && activeWindow === window) {
        event.preventDefault();
        return;
      }
      link.onClick?.(event);
    },
  });

  return (
    <SidebarLayouts.Rail
      logo={<SidebarLogoMark size={RAIL_LOGO_SIZE_PX} />}
      footer={
        <>
          {hasAdminAccess && (
            <div data-testid="AppRail/admin">
              <SidebarTab
                icon={SvgSettings}
                {...opening(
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
          icon={SvgHome}
          href={newSession.href}
          onClick={(event) => {
            if (!isPlainClick(event)) return;
            setFolded(false);
            // Already in Chat, a plain click keeps the current chat (an
            // incognito chat would end). New Session in the sidebar starts
            // over.
            if (activeWindow === "chat") {
              event.preventDefault();
              return;
            }
            const handledBefore = event.defaultPrevented;
            newSession.onClick(event);
            if (!handledBefore && event.defaultPrevented) resetNewSession();
          }}
          selected={activeWindow === "chat"}
        >
          {t("appRail.chat.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
      <SidebarLayouts.RailPeek peekKey="agents" data-testid="AppRail/agents">
        <SidebarTab
          icon={SvgOnyxOctagon}
          {...opening(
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
          {...opening(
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
          {...opening(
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
