/**
 * Small utilities for the Scheduled Tasks UI.
 */

import type { LinkValue, EffectivePolicy } from "@/lib/integrations/types";
import { stricterPolicy } from "@/lib/integrations/utils";
import type {
  ScheduledTaskListItem,
  TaskActionSettings,
  TaskActionView,
} from "@/lib/scheduledTasks/taskTypes";

export const INHERIT_ALL: TaskActionSettings = {
  default: "inherit",
  actions: {},
};

/** The task setting of an action, before the integration policy applies. */
export function taskActionValue(
  settings: TaskActionSettings,
  action: TaskActionView
): LinkValue {
  return settings.actions[action.id] ?? settings.default;
}

/** How a run of the task treats an action. */
export function taskActionPolicy(
  settings: TaskActionSettings,
  action: TaskActionView
): EffectivePolicy {
  const value = taskActionValue(settings, action);
  if (value === "blocked" || action.integration_policy === "blocked")
    return "blocked";
  if (value === "inherit") return action.integration_policy;
  // A locked action can only become stricter.
  if (action.locked) return stricterPolicy(action.integration_policy, value);
  return value;
}

function formatDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return "<1s";
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rs = s % 60;
  if (m < 60) return rs === 0 ? `${m}m` : `${m}m ${rs}s`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm === 0 ? `${h}h` : `${h}h ${rm}m`;
}

export function formatRunDuration(
  startedAt: string | null,
  finishedAt: string | null
): string {
  if (!startedAt || !finishedAt) return "—";
  const start = new Date(startedAt).getTime();
  const end = new Date(finishedAt).getTime();
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "—";
  return formatDurationMs(end - start);
}

/** Whether the task names a page that is gone, or that its owner can no
 * longer edit. Such a task is paused, and it cannot run or resume. */
export function isTaskPageGone(
  task: Pick<ScheduledTaskListItem, "page">
): boolean {
  return !!task.page && !task.page.available;
}

/** Whether the task shows as paused because its page is gone. A completed
 * task has no more runs, so it shows as completed. */
export function isPausedForGonePage(
  task: Pick<ScheduledTaskListItem, "page" | "status">
): boolean {
  return task.status !== "COMPLETED" && isTaskPageGone(task);
}

export function isRunUnviewed(run: {
  revision: number;
  viewed_revision: number | null;
}): boolean {
  return (run.viewed_revision ?? 0) < run.revision;
}
