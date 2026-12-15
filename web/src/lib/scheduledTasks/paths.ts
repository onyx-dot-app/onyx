export const SCHEDULED_TASKS_PATH = "/app/automations";

export const NEW_SCHEDULED_TASK_PATH = "/app/automations/new";

/** The new-task form, filled from a suggestion on the scheduled tasks page. */
export function newScheduledTaskFromTemplateHref(
  templateId: string
): `/app/automations/new?template=${string}` {
  return `/app/automations/new?template=${templateId}`;
}

export type ScheduledTaskPageTab = "runs" | "overview";

export function scheduledTaskHref(
  taskId: string,
  tab?: ScheduledTaskPageTab
): `/app/automations/${string}` {
  return tab && tab !== "runs"
    ? `/app/automations/${taskId}?tab=${tab}`
    : `/app/automations/${taskId}`;
}

export function editScheduledTaskHref(
  taskId: string
): `/app/automations/${string}/edit` {
  return `/app/automations/${taskId}/edit`;
}
