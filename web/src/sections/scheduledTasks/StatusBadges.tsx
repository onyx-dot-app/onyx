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
import type { ScheduledRunStatus } from "@/lib/scheduledTasks/types";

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

interface RunStatusBadgeProps {
  status: ScheduledRunStatus;
  errorClass: string | null;
}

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

export function RunStatusBadge({ status, errorClass }: RunStatusBadgeProps) {
  const t = useTranslations("scheduledTasks");
  if (isDroppedRun(status, errorClass)) {
    return (
      <Badge
        icon={SvgXCircle}
        color="default"
        title={t("runDropped")}
        tooltip={t("runDroppedTooltip")}
      />
    );
  }
  if (status === "SUCCEEDED" && errorClass === "step_limit") {
    return (
      <Badge
        icon={SvgAlertTriangle}
        color="warning"
        title={t("runStoppedEarly")}
        tooltip={t("runStoppedEarlyTooltip")}
      />
    );
  }
  const display = RUN_STATUS_DISPLAY[status];
  return (
    <Badge
      icon={display.icon}
      color={display.color}
      title={t("runStatus", { status })}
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
