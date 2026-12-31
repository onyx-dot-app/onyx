"use client";

import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSeeds } from "@/lib/dev/hooks";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import { LinkButton } from "@opal/components";
import { SvgCopy, SvgPauseCircle, SvgPlayCircle } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { richNodes } from "@opal/utils";
import TaskActionPoliciesSummary from "@/sections/scheduledTasks/TaskActionPoliciesSummary";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import {
  TASK_REFRESH_INTERVAL_MS,
  useScheduledTaskFormat,
  useTasksCrumb,
} from "@/lib/scheduledTasks/hooks";
import {
  duplicateScheduledTaskHref,
  editScheduledTaskHref,
  SCHEDULED_TASKS_PATH,
  scheduledTaskHref,
  type ScheduledTaskPageTab,
} from "@/lib/scheduledTasks/paths";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import { isPausedForGonePage } from "@/lib/scheduledTasks/utils";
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
  const headerCopy = useTranslations("customize.detail.header");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const timeFormat = useScheduledTaskFormat();
  const tasksCrumb = useTasksCrumb();
  const { automations, workspaceLoading = false, workspaceFailed } = useSeeds();
  const demo = isFixtureId(taskId);
  const {
    data: loadedTask,
    error,
    isLoading,
  } = useSWR<ScheduledTaskDetail>(
    demo ? null : SWR_KEYS.chatScheduledTask(taskId),
    errorHandlingFetcher,
    { refreshInterval: TASK_REFRESH_INTERVAL_MS }
  );
  const task = demo
    ? automations?.find((row) => row.id === taskId)
    : loadedTask;
  // A task deleted elsewhere is gone even while its old data is cached.
  const notFound = demo
    ? !workspaceLoading && !workspaceFailed && !task
    : error instanceof FetchError &&
      (error.status === 404 || error.status === 422);
  const actions = useScheduledTaskActions(task, () =>
    navigation.go(SCHEDULED_TASKS_PATH, { replace: true })
  );
  const schedule = task ? timeFormat.schedule(task) : undefined;
  const pageGone = !!task && isPausedForGonePage(task);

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
                !!task.page && {
                  label: t("overview.page"),
                  value: task.page.name
                    ? richNodes(
                        <LinkButton
                          href={hostedPagePath(task.page.artifact_id)}
                          target="_blank"
                        >
                          {task.page.name}
                        </LinkButton>
                      )
                    : t("overview.pageGone"),
                },
                {
                  label: t("overview.nextRun"),
                  value:
                    task.next_run_at && task.status === "ACTIVE" && !pageGone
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
        pageGone
          ? {
              title: tStatus("taskPageGone"),
              color: "warning",
              tooltip: tStatus("taskPageGoneTooltip"),
            }
          : task && task.status !== "ACTIVE"
            ? {
                title: tStatus("taskStatus", { status: task.status }),
                color: task.status === "COMPLETED" ? "success" : "default",
              }
            : undefined
      }
      description={schedule}
      loading={demo ? workspaceLoading : isLoading}
      notFound={notFound ? t("notFound") : false}
      error={
        !notFound && (demo ? workspaceFailed : error) && !task
          ? t("loadFailed")
          : false
      }
      tabs={tabs}
      tab={parseTab(searchParams.get("tab"))}
      onTabChange={(next) =>
        navigation.go(scheduledTaskHref(taskId, next), {
          replace: true,
          scroll: false,
        })
      }
      header={
        task && {
          edit: actions.demo
            ? undefined
            : {
                label: headerCopy("edit", { kind: "automation" }),
                href: editScheduledTaskHref(task.id),
              },
          remove: actions.demo
            ? undefined
            : {
                label: headerCopy("delete", { kind: "automation" }),
                disabled: actions.busy,
                onClick: actions.requestDelete,
              },
          overflow: {
            label: t("menu"),
            items: [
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
                      disabled: actions.busy || !actions.canToggle,
                      tooltip: actions.canToggle
                        ? undefined
                        : actions.pageGoneTooltip,
                      onSelect: actions.toggleStatus,
                    },
                  ]),
              {
                kind: "action",
                id: "duplicate",
                icon: SvgCopy,
                title: tActions("duplicate"),
                onSelect: () =>
                  navigation.go(duplicateScheduledTaskHref(task.id)),
              },
            ],
          },
          secondary: {
            label: tActions("runNow"),
            disabled: actions.busy || !actions.canRun,
            onClick: actions.runNow,
          },
        }
      }
    >
      {actions.modal}
    </CustomizePanel>
  );
}
