"use client";

import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import type { UseSearchableGridReturn } from "@opal/hooks";
import { SvgClock, SvgPlus } from "@opal/icons";
import { SettingsLayouts } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { GridSearchInput } from "@/lib/common/components";
import { NEW_SCHEDULED_TASK_PATH } from "@/lib/scheduledTasks/paths";

interface ScheduledTasksHeaderProps {
  /** From `useSearchableGrid`, which also gives the list its `gridRef`. */
  search: UseSearchableGridReturn;
  query: string;
  onQueryChange: (query: string) => void;
}

/** The header of the automations list. The page and its loading state render
 * it, so the loading state shows the same button as the page. */
export default function ScheduledTasksHeader({
  search,
  query,
  onQueryChange,
}: ScheduledTasksHeaderProps) {
  const t = useTranslations("scheduledTasks");
  const navigation = useNavigation();
  return (
    <SettingsLayouts.Header
      icon={SvgClock}
      title={t("home.title")}
      description={t("home.description")}
      stackActionsOnMobile
      actions={[
        <Button
          key="primary"
          icon={SvgPlus}
          {...navigation.linkTo(NEW_SCHEDULED_TASK_PATH)}
          // The full name, for a reader that does not see the page's title.
          aria-label={t("list.new")}
          data-testid="new-scheduled-task"
        >
          {t("list.newShort")}
        </Button>,
      ]}
    >
      <GridSearchInput
        search={search}
        value={query}
        onChange={onQueryChange}
        item={t("home.empty")}
        label={t("home.search")}
      />
    </SettingsLayouts.Header>
  );
}
