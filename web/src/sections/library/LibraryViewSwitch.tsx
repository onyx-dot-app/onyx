"use client";

import { useTranslations } from "next-intl";
import { Tabs } from "@opal/components";
import { useNavigation } from "@opal/navigation";
import useScreenSize from "@/hooks/useScreenSize";
import { useCurrentLibraryView } from "@/lib/library/hooks";
import { LIBRARY_VIEWS } from "@/lib/library/paths";

/**
 * Home and My files on a phone, where the sidebar is closed.
 * Wider screens show the sidebar, so this renders nothing.
 */
export default function LibraryViewSwitch() {
  const t = useTranslations("library.sidebar");
  const navigation = useNavigation();
  const { isMobile } = useScreenSize();
  const currentView = useCurrentLibraryView();
  if (!isMobile) return null;
  return (
    <Tabs
      value={currentView ?? ""}
      onValueChange={(value) => {
        const target = LIBRARY_VIEWS.find(({ view }) => view === value);
        if (target) navigation.go(target.href);
      }}
    >
      <Tabs.List aria-label={t("title")} data-testid="library-view-switch">
        {LIBRARY_VIEWS.map(({ view }) => (
          <Tabs.Trigger key={view} value={view}>
            {t(view)}
          </Tabs.Trigger>
        ))}
      </Tabs.List>
    </Tabs>
  );
}
