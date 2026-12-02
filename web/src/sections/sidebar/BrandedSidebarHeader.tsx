"use client";

import { useTranslations } from "next-intl";
import { SidebarLayouts } from "@opal/layouts";
import { SidebarLogoMark, SidebarWordmark } from "@/lib/app/components";
import { useShowLogoWhenFolded, useWindowHomes } from "@/lib/sidebar/hooks";
import type { SidebarWindow } from "@/lib/sidebar/utils";
import { useRailLink } from "@/sections/sidebar/railLinks";

const SIDEBAR_LOGO_SIZE_PX = 28;

interface BrandedSidebarHeaderProps {
  /**
   * The rail window this sidebar shows. Under the rail, the logo goes to its
   * home, and in Admin to Chats. Without it, the logo is not a link.
   */
  railWindow?: SidebarWindow;
  /** Pinned content below the brand row, e.g. the sidebar's top tabs. */
  children?: React.ReactNode;
}

/**
 * The sidebar header with the workspace's branding: the logo mark, the
 * wordmark, and whether the folded sidebar keeps the logo. The app, admin and
 * Craft sidebars all render it, so their headers cannot drift apart. Under
 * the rail, the logo goes to `railWindow`'s home, as its rail tab does. The
 * admin panel is a side trip, and the admin gear already goes to its home, so
 * there the logo returns to Chats, where the Chats tab goes.
 */
export default function BrandedSidebarHeader({
  railWindow,
  children,
}: BrandedSidebarHeaderProps) {
  const t = useTranslations("sidebar");
  const showLogoWhenFolded = useShowLogoWhenFolded();
  const homes = useWindowHomes();
  const railLink = useRailLink();
  const logoLink =
    railWindow === "admin" ? railLink("chat") : railWindow && homes[railWindow];
  return (
    <SidebarLayouts.Header
      logo={<SidebarLogoMark size={SIDEBAR_LOGO_SIZE_PX} />}
      wordmark={<SidebarWordmark size={SIDEBAR_LOGO_SIZE_PX} />}
      showLogoWhenFolded={showLogoWhenFolded}
      home={
        logoLink && {
          link: logoLink,
          label:
            railWindow === "admin" ? t("appRail.chat.label") : t("brand.home"),
        }
      }
    >
      {children}
    </SidebarLayouts.Header>
  );
}
