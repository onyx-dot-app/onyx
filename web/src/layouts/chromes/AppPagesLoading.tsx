"use client";

import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { useSearchableGrid } from "@opal/hooks";
import { SvgPlus } from "@opal/icons";
import { Section, SettingsLayouts } from "@opal/layouts";
import { ChatInputLoader } from "@opal/loaders";
import {
  CUSTOMIZE_TABS,
  type CustomizeTab,
  customizeTabHref,
} from "@/lib/customize/paths";
import { useCustomizeTabAccess } from "@/lib/customize/hooks";
import CustomizeLayout, {
  CUSTOMIZE_ITEM_SELECTOR,
} from "@/sections/customize/CustomizeLayout";
import ScheduledTasksHeader from "@/sections/scheduledTasks/ScheduledTasksHeader";

/** The automations list while its route loads: the page's own header, so
 * its button does not come in after the page. */
export function AutomationsLoading() {
  const search = useSearchableGrid({
    query: "",
    setQuery: ignoreQuery,
    itemSelector: CUSTOMIZE_ITEM_SELECTOR,
  });
  return (
    <SettingsLayouts.Root width="lg" loading>
      <ScheduledTasksHeader
        search={search}
        query=""
        onQueryChange={ignoreQuery}
      />
      <SettingsLayouts.Body />
    </SettingsLayouts.Root>
  );
}

/** The Customize list of `pathname`, if it is one: each has a loader here. */
export function customizeListTab(pathname: string): CustomizeTab | null {
  return (
    CUSTOMIZE_TABS.find((tab) => customizeTabHref(tab) === pathname) ?? null
  );
}

function ignoreQuery() {}

/**
 * A Customize list (skills, integrations, plugins) while its route loads: the
 * list's own layout, so its header is the one that the page shows.
 */
export function CustomizeListLoading({ tab }: { tab: CustomizeTab }) {
  const t = useTranslations("customize");
  const addSkillCopy = useTranslations("customize.skills.add");
  const addIntegrationCopy = useTranslations("admin.integrations.add");
  const { canAdd, canManage } = useCustomizeTabAccess(tab);
  return (
    <CustomizeLayout
      tab={tab}
      onQueryChange={ignoreQuery}
      adminLink={canManage}
      // The page's Add, in its place, so the header keeps it while the
      // route loads. It opens nothing until the page shows.
      controls={
        canAdd && (
          <Button icon={SvgPlus} tabIndex={-1} aria-hidden>
            {tab === "integrations"
              ? addIntegrationCopy("label")
              : addSkillCopy("label")}
          </Button>
        )
      }
      loading
    >
      {null}
    </CustomizeLayout>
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
