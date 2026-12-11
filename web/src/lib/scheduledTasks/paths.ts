export const SCHEDULED_TASKS_PATH = "/app/scheduled-tasks";

export const NEW_SCHEDULED_TASK_PATH = "/app/scheduled-tasks/new";

/** The new-task form, filled from a suggestion on the scheduled tasks page. */
export function newScheduledTaskFromTemplateHref(
  templateId: string
): `/app/scheduled-tasks/new?template=${string}` {
  return `/app/scheduled-tasks/new?template=${templateId}`;
}

export type ScheduledTaskPageTab = "runs" | "overview";

export function scheduledTaskHref(
  taskId: string,
  tab?: ScheduledTaskPageTab
): `/app/scheduled-tasks/${string}` {
  return tab && tab !== "runs"
    ? `/app/scheduled-tasks/${taskId}?tab=${tab}`
    : `/app/scheduled-tasks/${taskId}`;
}

export function editScheduledTaskHref(
  taskId: string
): `/app/scheduled-tasks/${string}/edit` {
  return `/app/scheduled-tasks/${taskId}/edit`;
}
