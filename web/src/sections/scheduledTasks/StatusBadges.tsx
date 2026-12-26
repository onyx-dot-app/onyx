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

/** The icon, color and words of a run status. A dropped run and a run that
 * stopped early show their own state, not the stored status. */
function useRunStatusDisplay(): (
  status: ScheduledRunStatus,
  errorClass: string | null
) => RunStatusDisplay {
  const t = useTranslations("scheduledTasks");
  return (status, errorClass) => {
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
    return { ...RUN_STATUS_DISPLAY[status], label: t("runStatus", { status }) };
  };
}

interface RunStatusBadgeProps {
  status: ScheduledRunStatus;
  errorClass: string | null;
}

export function RunStatusBadge({ status, errorClass }: RunStatusBadgeProps) {
  const display = useRunStatusDisplay()(status, errorClass);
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
  run: Pick<
    ScheduledRunSummary,
    "status" | "error_class" | "started_at" | "finished_at"
  >;
}

/** The status of a task's last run and how long ago it ended (or started,
 * while it has not ended). The tooltip gives the exact time. */
export function LastRunBadge({ run }: LastRunBadgeProps) {
  const t = useTranslations("scheduledTasks.home.row");
  const fmt = useScheduledTaskFormat();
  const now = useNowMinute();
  const display = useRunStatusDisplay()(run.status, run.error_class);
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
}

export function TaskStatusBadge({ status }: TaskStatusBadgeProps) {
  const t = useTranslations("scheduledTasks");
  const display = TASK_STATUS_DISPLAY[status];
  return (
    <Badge
      icon={display.icon}
      color={display.color}
      title={t("taskStatus", { status })}
    />
  );
}
