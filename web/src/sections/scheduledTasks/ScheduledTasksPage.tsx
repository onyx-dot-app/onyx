"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  IconTooltip,
  InputTypeIn,
  LineItemButton,
} from "@opal/components";
import { Section, SettingsLayouts } from "@opal/layouts";
import { SvgAlertTriangle, SvgClock, SvgPlus } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { SearchableListBody } from "@/lib/common/components";
import {
  useIntegrationProblemText,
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
  const problemText = useIntegrationProblemText();
  const { data, error, isLoading } = useScheduledTasks();
  const [searchQuery, setSearchQuery] = useState("");
  const query = searchQuery.trim().toLowerCase();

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
        title={t("home.title")}
        stackActionsOnMobile
        actions={[
          <Section key="search" height="auto" basis={16}>
            <InputTypeIn
              icon="search"
              value={searchQuery}
              placeholder={t("home.search")}
              aria-label={t("home.search")}
              onChange={(event) => setSearchQuery(event.target.value)}
            />
          </Section>,
          <Button
            key="primary"
            icon={SvgPlus}
            {...navigation.linkTo(NEW_SCHEDULED_TASK_PATH)}
            data-testid="new-scheduled-task"
          >
            {t("list.new")}
          </Button>,
        ]}
      />
      <SettingsLayouts.Body>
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
                    {task.integration_problems.length > 0 && (
                      <IconTooltip
                        icon={SvgAlertTriangle}
                        status="warning"
                        tooltip={task.integration_problems
                          .map(problemText)
                          .join(" ")}
                        aria-label={task.integration_problems
                          .map(problemText)
                          .join(" ")}
                      />
                    )}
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
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
