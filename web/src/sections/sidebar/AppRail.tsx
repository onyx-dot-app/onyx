"use client";

import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts, useSidebarState } from "@opal/layouts";
import { isPlainClick, type LinkProps } from "@opal/navigation";
import {
  SvgClock,
  SvgBubbleText,
  SvgLibrary,
  SvgOnyxOctagon,
  SvgSettings,
  SvgSliders,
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
import GettingStartedRailTab from "@/sections/playground-onboarding/GettingStartedRailTab";
import { useSettings } from "@/lib/settings/hooks";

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

/** The app's window rail: Chats, Agents, Library, Scheduled and Customize, then
 * admin and account. */
export default function AppRail() {
  const t = useTranslations("sidebar");
  const activeWindow = useSidebarWindow();
  const { hasAdminAccess, user } = useUser();
  // Customize holds the user's own settings; an anonymous user has none.
  const anonymous = !!user?.is_anonymous_user;
  const libraryAvailable = useSettings().chat_sandbox_available ?? false;
  const railLink = useRailLink();
  useRecordWindowPlace();
  const unviewedTaskCount = useUnviewedChatScheduledTaskCount();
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

  return (
    <SidebarLayouts.Rail
      logo={<SidebarLogoMark size={RAIL_LOGO_SIZE_PX} />}
      footer={
        <>
          <GettingStartedRailTab chatLink={tab("chat")} />
          {hasAdminAccess && (
            <div data-testid="AppRail/admin">
              <SidebarTab
                icon={SvgSettings}
                {...tab("admin")}
                selected={activeWindow === "admin"}
              >
                {t("appSidebar.adminPanel.label")}
              </SidebarTab>
            </div>
          )}
          <AccountPopover />
        </>
      }
    >
      <SidebarLayouts.RailPeek peekKey="chat" data-testid="AppRail/chat">
        <SidebarTab
          icon={SvgBubbleText}
          {...tab("chat")}
          selected={activeWindow === "chat"}
        >
          {t("appRail.chat.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
      <SidebarLayouts.RailPeek peekKey="agents" data-testid="AppRail/agents">
        <SidebarTab
          icon={SvgOnyxOctagon}
          {...tab("agents")}
          selected={activeWindow === "agents"}
        >
          {t("appRail.agents.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
      {libraryAvailable && (
        <SidebarLayouts.RailPeek
          peekKey="library"
          data-testid="AppRail/library"
        >
          <SidebarTab
            icon={SvgLibrary}
            {...tab("library")}
            selected={activeWindow === "library"}
          >
            {t("appRail.library.label")}
          </SidebarTab>
        </SidebarLayouts.RailPeek>
      )}
      <SidebarLayouts.RailPeek
        peekKey="scheduled"
        data-testid="AppRail/scheduled"
      >
        <SidebarTab
          icon={unviewedTaskCount > 0 ? ScheduledUnseenIcon : SvgClock}
          {...tab("scheduled")}
          selected={activeWindow === "scheduled"}
        >
          {t("appRail.scheduled.label")}
        </SidebarTab>
      </SidebarLayouts.RailPeek>
      {!anonymous && (
        <SidebarLayouts.RailPeek
          peekKey="customize"
          data-testid="AppRail/customize"
        >
          <SidebarTab
            icon={SvgSliders}
            {...tab("customize")}
            selected={activeWindow === "customize"}
          >
            {t("appSidebar.customize.label")}
          </SidebarTab>
        </SidebarLayouts.RailPeek>
      )}
    </SidebarLayouts.Rail>
  );
}
