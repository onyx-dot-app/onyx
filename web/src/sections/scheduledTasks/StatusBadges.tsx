"use client";

import { useTranslations } from "next-intl";
import { Badge } from "@opal/components";
import {
  SvgAlertCircle,
  SvgAlertTriangle,
  SvgCheckCircle,
  SvgClock,
  SvgLoader,
  SvgPauseCircle,
  SvgPlayCircle,
  SvgShield,
  SvgXCircle,
} from "@opal/icons";
import type { IconFunctionComponent, StatusColor } from "@opal/types";
import type { ScheduledTaskStatus } from "@/lib/scheduledTasks/taskTypes";
import type {
  ScheduledRunStatus,
  ScheduledRunSummary,
} from "@/lib/scheduledTasks/types";
import { useNowMinute } from "@opal/hooks";
import { useScheduledTaskFormat } from "@/lib/scheduledTasks/hooks";

const RUN_STATUS_DISPLAY = {
  QUEUED: { icon: SvgClock, color: "queued" },
  RUNNING: { icon: SvgLoader, color: "info" },
  AWAITING_APPROVAL: { icon: SvgShield, color: "warning" },
  SUCCEEDED: { icon: SvgCheckCircle, color: "success" },
  FAILED: { icon: SvgAlertCircle, color: "error" },
  CANCELLED: { icon: SvgXCircle, color: "default" },
  SKIPPED: { icon: SvgClock, color: "default" },
} satisfies Record<
  ScheduledRunStatus,
  { icon: IconFunctionComponent; color: StatusColor }
>;

// A worker problem stopped these runs, so the task did not fail.
const DROPPED_ERROR_CLASSES = new Set(["no_worker", "worker_stopped", "stuck"]);

export function isDroppedRun(
  status: ScheduledRunStatus,
  errorClass: string | null
): boolean {
  return (
    status === "FAILED" &&
    errorClass !== null &&
    DROPPED_ERROR_CLASSES.has(errorClass)
  );
}

interface RunStatusDisplay {
  icon: IconFunctionComponent;
  color: StatusColor;
  label: string;
  tooltip?: string;
}

type ShownRun = Pick<
  ScheduledRunSummary,
  "status" | "error_class" | "published_page_version" | "page_data_revision"
>;

/** The icon, color and words of a run status. A dropped run, a run that
 * stopped early and a run that updated its automation's page show their own
 * state, not the stored status. */
function useRunStatusDisplay(): (run: ShownRun) => RunStatusDisplay {
  const t = useTranslations("scheduledTasks");
  return (run) => {
    const { status, error_class: errorClass } = run;
    if (isDroppedRun(status, errorClass)) {
      return {
        icon: SvgXCircle,
        color: "default",
        label: t("runDropped"),
        tooltip: t("runDroppedTooltip"),
      };
    }
    if (status === "SUCCEEDED" && errorClass === "step_limit") {
      return {
        icon: SvgAlertTriangle,
        color: "warning",
        label: t("runStoppedEarly"),
        tooltip: t("runStoppedEarlyTooltip"),
      };
    }
    if (
      status === "SUCCEEDED" &&
      (typeof run.published_page_version === "number" ||
        typeof run.page_data_revision === "number")
    )
      return { ...RUN_STATUS_DISPLAY[status], label: t("runPageUpdated") };
    return { ...RUN_STATUS_DISPLAY[status], label: t("runStatus", { status }) };
  };
}

interface RunStatusBadgeProps {
  run: ShownRun;
}

export function RunStatusBadge({ run }: RunStatusBadgeProps) {
  const display = useRunStatusDisplay()(run);
  return (
    <Badge
      icon={display.icon}
      color={display.color}
      title={display.label}
      tooltip={display.tooltip}
    />
  );
}

interface LastRunBadgeProps {
  run: ShownRun & Pick<ScheduledRunSummary, "started_at" | "finished_at">;
}

/** The status of a task's last run and how long ago it ended (or started,
 * while it has not ended). The tooltip gives the exact time. */
export function LastRunBadge({ run }: LastRunBadgeProps) {
  const t = useTranslations("scheduledTasks.home.row");
  const fmt = useScheduledTaskFormat();
  const now = useNowMinute();
  const display = useRunStatusDisplay()(run);
  const time = run.finished_at ?? run.started_at;
  return (
    <Badge
      icon={display.icon}
      color={display.color}
      title={t("lastRun", {
        status: display.label,
        // The minute tick can be older than a run that ended in this minute.
        time: fmt.relative(time, Math.max(now, Date.parse(time))),
      })}
      tooltip={fmt.absolute(time)}
    />
  );
}

const TASK_STATUS_DISPLAY = {
  ACTIVE: { icon: SvgPlayCircle, color: "success" },
  PAUSED: { icon: SvgPauseCircle, color: "default" },
  COMPLETED: { icon: SvgCheckCircle, color: "default" },
} satisfies Record<
  ScheduledTaskStatus,
  { icon: IconFunctionComponent; color: StatusColor }
>;

interface TaskStatusBadgeProps {
  status: ScheduledTaskStatus;
  /** The task's page is gone (`isPausedForGonePage`), which is why the task is
   * paused. */
  pageGone?: boolean;
}

export function TaskStatusBadge({
  status,
  pageGone = false,
}: TaskStatusBadgeProps) {
  const t = useTranslations("scheduledTasks");
  if (pageGone)
    return (
      <Badge
        icon={SvgAlertTriangle}
        color="warning"
        title={t("taskPageGone")}
        tooltip={t("taskPageGoneTooltip")}
      />
    );
  const display = TASK_STATUS_DISPLAY[status];
  return (
    <Badge
      icon={display.icon}
      color={display.color}
      title={t("taskStatus", { status })}
    />
  );
}
