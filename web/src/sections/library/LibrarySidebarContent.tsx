"use client";

import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { SvgFiles, SvgFolder } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { useCurrentLibraryView } from "@/lib/library/hooks";
import { LIBRARY_VIEWS, type LibraryView } from "@/lib/library/paths";

const VIEW_ICONS: Record<LibraryView, IconFunctionComponent> = {
  all: SvgFiles,
  myFiles: SvgFolder,
};

/** The Library window: All and My files. */
export default function LibrarySidebarContent() {
  const t = useTranslations("library.sidebar");
  const navigation = useNavigation();
  const currentView = useCurrentLibraryView();
  return (
    <SidebarLayouts.Body scrollKey="library-sidebar">
      <SidebarLayouts.Section title={t("title")}>
        {LIBRARY_VIEWS.map(({ view, href }) => (
          <SidebarTab
            key={view}
            icon={VIEW_ICONS[view]}
            {...navigation.linkTo(href, { scroll: false })}
            selected={currentView === view}
          >
            {t(view)}
          </SidebarTab>
        ))}
      </SidebarLayouts.Section>
    </SidebarLayouts.Body>
  );
}
