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

interface RunStatusBadgeProps {
  status: ScheduledRunStatus;
  errorClass: string | null;
}

// No worker ran these runs, so the task did not fail.
const DROPPED_ERROR_CLASSES = new Set(["no_worker", "worker_stopped", "stuck"]);

export function RunStatusBadge({ status, errorClass }: RunStatusBadgeProps) {
  const t = useTranslations("scheduledTasks");
  if (
    status === "FAILED" &&
    errorClass &&
    DROPPED_ERROR_CLASSES.has(errorClass)
  ) {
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

interface LastRunBadgeProps {
  run: Pick<ScheduledRunSummary, "status" | "started_at" | "finished_at">;
}

/** The status of a task's last run and how long ago it ended (or started,
 * while it has not ended). The tooltip gives the exact time. */
export function LastRunBadge({ run }: LastRunBadgeProps) {
  const t = useTranslations("scheduledTasks.home.row");
  const fmt = useScheduledTaskFormat();
  const display = RUN_STATUS_DISPLAY[run.status];
  const time = run.finished_at ?? run.started_at;
  return (
    <Badge
      icon={display.icon}
      color={display.color}
      title={t("lastRun", { status: run.status, time: fmt.relative(time) })}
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
