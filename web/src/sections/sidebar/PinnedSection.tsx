"use client";

import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts } from "@opal/layouts";
import { useNavigation, usePathname } from "@opal/navigation";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { usePinnedHostedPages } from "@/lib/hostedPages/hooks";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import { getFileIcon } from "@/lib/utils";

/** The hosted pages that the user pinned, earliest pin first, each a link
 * to the page. It shows only when there is one. */
export default function PinnedSection() {
  const t = useTranslations("sidebar");
  const navigation = useNavigation();
  const pathname = usePathname();
  const { data: pages } = usePinnedHostedPages();
  if (!pages || pages.length === 0) return null;
  return (
    <SidebarLayouts.Section title={t("appSidebar.pinned.title")}>
      {pages.map((page) => {
        const href = hostedPagePath(page.artifact_id);
        return (
          <SidebarTab
            key={page.artifact_id}
            icon={getFileIcon(page.name)}
            {...navigation.linkTo(href)}
            selected={pathname === href}
          >
            {publishedFileLabel(page)}
          </SidebarTab>
        );
      })}
    </SidebarLayouts.Section>
  );
}
