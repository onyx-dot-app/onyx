"use client";

import useSWR from "swr";
import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import { useScreenSize } from "@opal/hooks";
import {
  SvgEdit,
  SvgMoreHorizontal,
  SvgPauseCircle,
  SvgPlayCircle,
  SvgTrash,
  SvgZap,
} from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import TaskActionPoliciesSummary from "@/sections/scheduledTasks/TaskActionPoliciesSummary";
import TaskIntegrationAlert from "@/sections/scheduledTasks/TaskIntegrationAlert";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import {
  TASK_REFRESH_INTERVAL_MS,
  useScheduledTaskFormat,
  useTasksCrumb,
} from "@/lib/scheduledTasks/hooks";
import {
  editScheduledTaskHref,
  SCHEDULED_TASKS_PATH,
  scheduledTaskHref,
  type ScheduledTaskPageTab,
} from "@/lib/scheduledTasks/paths";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import ScheduledRunHistory from "@/sections/scheduledTasks/ScheduledRunHistory";
import { useScheduledTaskActions } from "@/sections/scheduledTasks/ScheduledTaskMenu";

function parseTab(value: string | null): ScheduledTaskPageTab {
  return value === "overview" ? value : "runs";
}

interface ScheduledTaskPageProps {
  taskId: string;
}

export default function ScheduledTaskPage({ taskId }: ScheduledTaskPageProps) {
  const t = useTranslations("scheduledTasks.detail");
  const tActions = useTranslations("scheduledTasks.actions");
  const tStatus = useTranslations("scheduledTasks");
  const navigation = useNavigation();
  const { isMobile } = useScreenSize();
  const searchParams = useSearchParams();
  const timeFormat = useScheduledTaskFormat();
  const tasksCrumb = useTasksCrumb();
  const {
    data: task,
    error,
    isLoading,
  } = useSWR<ScheduledTaskDetail>(
    SWR_KEYS.chatScheduledTask(taskId),
    errorHandlingFetcher,
    { refreshInterval: TASK_REFRESH_INTERVAL_MS }
  );
  // A task deleted elsewhere is gone even while its old data is cached.
  const notFound =
    error instanceof FetchError &&
    (error.status === 404 || error.status === 422);
  const actions = useScheduledTaskActions(task, () =>
    navigation.go(SCHEDULED_TASKS_PATH, { replace: true })
  );
  const schedule = task ? timeFormat.schedule(task) : undefined;

  const tabs: DetailTab<ScheduledTaskPageTab>[] | null = task
    ? [
        {
          value: "runs",
          label: t("tabs.runs"),
          content: <ScheduledRunHistory taskId={task.id} />,
        },
        {
          value: "overview",
          label: t("tabs.overview"),
          content: (
            <DetailOverview
              description={{ label: t("overview.prompt"), text: task.prompt }}
              facts={[
                { label: t("overview.schedule"), value: schedule ?? "" },
                { label: t("overview.timeZone"), value: task.timezone },
                {
                  label: t("overview.nextRun"),
                  value:
                    task.next_run_at && task.status === "ACTIVE"
                      ? t("overview.nextRunTime", {
                          time: timeFormat.absolute(
                            task.next_run_at,
                            task.timezone
                          ),
                          timeZone: task.timezone,
                        })
                      : t("overview.notScheduled"),
                },
                {
                  label: t("overview.lastRun"),
                  value: task.last_run
                    ? timeFormat.absolute(task.last_run.started_at)
                    : t("overview.never"),
                },
              ]}
              footer={
                <TaskActionPoliciesSummary
                  url={SWR_KEYS.chatScheduledTaskActionPolicies(task.id)}
                />
              }
            />
          ),
        },
      ]
    : null;

  return (
    <CustomizePanel
      trail={[tasksCrumb]}
      title={task?.name ?? t("title")}
      badge={
        task && task.status !== "ACTIVE"
          ? {
              title: tStatus("taskStatus", { status: task.status }),
              color: task.status === "COMPLETED" ? "success" : "default",
            }
          : undefined
      }
      description={schedule}
      status={task && <TaskIntegrationAlert task={task} />}
      loading={isLoading}
      notFound={notFound ? t("notFound") : false}
      error={!notFound && error && !task ? t("loadFailed") : false}
      tabs={tabs}
      tab={parseTab(searchParams.get("tab"))}
      onTabChange={(next) =>
        navigation.go(scheduledTaskHref(taskId, next), {
          replace: true,
          scroll: false,
        })
      }
      actions={
        task
          ? [
              <Button
                key="run"
                icon={SvgZap}
                prominence="secondary"
                disabled={actions.busy}
                onClick={actions.runNow}
                data-testid="run-scheduled-task-now"
                aria-label={isMobile ? tActions("runNow") : undefined}
                tooltip={isMobile ? tActions("runNow") : undefined}
              >
                {isMobile ? undefined : tActions("runNow")}
              </Button>,
              <Button
                key="edit"
                icon={SvgEdit}
                prominence="secondary"
                aria-label={isMobile ? tActions("edit") : undefined}
                tooltip={isMobile ? tActions("edit") : undefined}
                {...navigation.linkTo(editScheduledTaskHref(task.id))}
              >
                {isMobile ? undefined : tActions("edit")}
              </Button>,
              <Dropdown key="menu" align="end">
                <Dropdown.Trigger asChild>
                  <Button
                    prominence="tertiary"
                    icon={SvgMoreHorizontal}
                    aria-label={t("menu")}
                    tooltip={t("menu")}
                  />
                </Dropdown.Trigger>
                <Dropdown.Data
                  label={t("menu")}
                  items={[
                    ...(task.status === "COMPLETED"
                      ? []
                      : [
                          {
                            kind: "action" as const,
                            id: "status",
                            icon:
                              task.status === "ACTIVE"
                                ? SvgPauseCircle
                                : SvgPlayCircle,
                            title: tActions(
                              task.status === "ACTIVE" ? "pause" : "resume"
                            ),
                            disabled: actions.busy,
                            onSelect: actions.toggleStatus,
                          },
                        ]),
                    {
                      kind: "action",
                      id: "delete",
                      icon: SvgTrash,
                      title: tActions("delete"),
                      danger: true,
                      disabled: actions.busy,
                      onSelect: actions.requestDelete,
                    },
                  ]}
                />
              </Dropdown>,
            ]
          : undefined
      }
    >
      {actions.modal}
    </CustomizePanel>
  );
}
