"use client";

import { useTranslations } from "next-intl";
import { ProgressRing, SidebarTab } from "@opal/components";
import { SvgCheckCircle } from "@opal/icons";
import { useSidebarState } from "@opal/layouts";
import type { LinkProps } from "@opal/navigation";
import type { IconProps } from "@opal/types";
import {
  type GettingStarted,
  useGettingStarted,
} from "@/lib/playground-onboarding/hooks";
import { useSidebarWindow } from "@/lib/sidebar/hooks";

/** A sidebar tab's icon box; the tab gives its icon a class, not a size. */
const TAB_ICON_SIZE_PX = 16;

interface ChecklistRingIconProps extends IconProps {
  progress: GettingStarted;
}

/** The checklist's progress as a rail icon: a ring, or a tick once all is
 * done. */
function ChecklistRingIcon({
  progress,
  size = TAB_ICON_SIZE_PX,
}: ChecklistRingIconProps) {
  return progress.current === null ? (
    <SvgCheckCircle size={size} className="stroke-status-success-05" />
  ) : (
    <ProgressRing
      value={progress.done}
      max={progress.total}
      size={Number(size)}
      aria-hidden
    />
  );
}

interface GettingStartedRailTabProps {
  /** The Chats tab's link, which shows the card. */
  chatLink: LinkProps;
}

/** In the rail wherever the getting-started card is out of view: other
 * windows, and Chats with the panel folded. */
export default function GettingStartedRailTab({
  chatLink,
}: GettingStartedRailTabProps) {
  const t = useTranslations("onboarding.playground.checklist");
  const progress = useGettingStarted();
  const activeWindow = useSidebarWindow();
  const { folded } = useSidebarState();
  if (!progress || (activeWindow === "chat" && !folded)) return null;
  return (
    <div data-testid="AppRail/getting-started">
      <SidebarTab
        icon={(props) => <ChecklistRingIcon progress={progress} {...props} />}
        {...chatLink}
      >
        {t("rail.label", { done: progress.done, total: progress.total })}
      </SidebarTab>
    </div>
  );
}
