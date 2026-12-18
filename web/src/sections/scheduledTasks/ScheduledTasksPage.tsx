"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, LineItemButton } from "@opal/components";
import { useSearchableGrid } from "@opal/hooks";
import { Section, SettingsLayouts } from "@opal/layouts";
import { SvgClock, SvgPlus } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { GridSearchInput, SearchableListBody } from "@/lib/common/components";
import { CUSTOMIZE_ITEM_SELECTOR } from "@/sections/customize/CustomizeLayout";
import {
  useScheduledTaskFormat,
  useScheduledTasks,
} from "@/lib/scheduledTasks/hooks";
import {
  NEW_SCHEDULED_TASK_PATH,
  newScheduledTaskFromTemplateHref,
  scheduledTaskHref,
} from "@/lib/scheduledTasks/paths";
import {
  SCHEDULED_TASK_TEMPLATE_IDS,
  SCHEDULED_TASK_TEMPLATES,
} from "@/lib/scheduledTasks/templates";
import CustomizeGroup from "@/sections/customize/CustomizeGroup";
import ScheduledTaskMenu from "@/sections/scheduledTasks/ScheduledTaskMenu";
import { TaskStatusBadge } from "@/sections/scheduledTasks/StatusBadges";

/** The Scheduled window's page: the user's tasks, then suggestions that
 * open the new-task form filled in. */
export default function ScheduledTasksPage() {
  const t = useTranslations("scheduledTasks");
  const navigation = useNavigation();
  const fmt = useScheduledTaskFormat();
  const { data, error, isLoading } = useScheduledTasks();
  const [searchQuery, setSearchQuery] = useState("");
  const query = searchQuery.trim().toLowerCase();
  const search = useSearchableGrid({
    query: searchQuery,
    setQuery: setSearchQuery,
    itemSelector: CUSTOMIZE_ITEM_SELECTOR,
  });
  const { gridRef } = search;

  const tasks = (data?.items ?? []).filter((task) =>
    task.name.toLowerCase().includes(query)
  );
  const suggestions = SCHEDULED_TASK_TEMPLATE_IDS.filter((id) =>
    [t(`templates.${id}.title`), t(`templates.${id}.description`)].some(
      (text) => text.toLowerCase().includes(query)
    )
  );

  return (
    <SettingsLayouts.Root
      width="lg"
      loading={isLoading}
      // A failed refresh keeps the tasks already shown.
      error={!!error && !data}
      data-testid="ScheduledTasksPage"
    >
      <SettingsLayouts.Header
        icon={SvgClock}
        title={t("home.title")}
        stackActionsOnMobile
        actions={[
          <Button
            key="primary"
            icon={SvgPlus}
            {...navigation.linkTo(NEW_SCHEDULED_TASK_PATH)}
            data-testid="new-scheduled-task"
          >
            {t("list.new")}
          </Button>,
        ]}
      >
        <GridSearchInput
          search={search}
          value={searchQuery}
          onChange={setSearchQuery}
          item={t("home.empty")}
          label={t("home.search")}
        />
      </SettingsLayouts.Header>
      <SettingsLayouts.Body>
        {/* The arrow keys move between the rows in here. It has a box, so
            the pointer reaches it and ends keyboard mode. */}
        <Section ref={gridRef} gap={8} alignItems="stretch" height="auto">
          <SearchableListBody
            query={searchQuery}
            hasMatches={tasks.length > 0 || suggestions.length > 0}
            item={t("home.empty")}
            emptyDescription={t("home.noTasks")}
          >
            <CustomizeGroup title={t("home.sections.mine")}>
              {tasks.map((task) => (
                <LineItemButton
                  key={task.id}
                  data-customize-item=""
                  icon={SvgClock}
                  title={task.name}
                  titleMaxLines={1}
                  description={
                    task.status === "ACTIVE" && task.next_run_at
                      ? t("home.row.nextRun", {
                          schedule: fmt.schedule(task),
                          time: fmt.relative(task.next_run_at),
                        })
                      : fmt.schedule(task)
                  }
                  descriptionMaxLines={1}
                  onClick={() => navigation.go(scheduledTaskHref(task.id))}
                  rightChildren={
                    <Section
                      flexDirection="row"
                      width="auto"
                      height="auto"
                      gap={0.5}
                    >
                      {task.status !== "ACTIVE" && (
                        <TaskStatusBadge status={task.status} />
                      )}
                      <ScheduledTaskMenu task={task} />
                    </Section>
                  }
                />
              ))}
            </CustomizeGroup>
            <CustomizeGroup title={t("home.sections.suggested")}>
              {suggestions.map((id) => (
                <LineItemButton
                  key={id}
                  data-customize-item=""
                  icon={SCHEDULED_TASK_TEMPLATES[id].icon}
                  title={t(`templates.${id}.title`)}
                  titleMaxLines={1}
                  description={t("home.row.suggestion", {
                    schedule: fmt.schedule({
                      editor_state: {
                        mode: "daily_weekly",
                        payload: SCHEDULED_TASK_TEMPLATES[id].schedule,
                      },
                      human_readable_schedule: "",
                    }),
                    description: t(`templates.${id}.description`),
                  })}
                  descriptionMaxLines={1}
                  {...navigation.linkTo(newScheduledTaskFromTemplateHref(id))}
                  data-testid={`scheduled-task-template-${id}`}
                />
              ))}
            </CustomizeGroup>
          </SearchableListBody>
        </Section>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
