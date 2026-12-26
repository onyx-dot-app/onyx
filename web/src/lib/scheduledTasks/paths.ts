import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { handOffChatPrompt } from "@/lib/chat/promptHandoff";
import { routeWithQuery } from "@/lib/routes";

export const SCHEDULED_TASKS_PATH = "/app/automations";

export const NEW_SCHEDULED_TASK_PATH = "/app/automations/new";

/** The new-task form, filled from a suggestion on the scheduled tasks page. */
export function newScheduledTaskFromTemplateHref(
  templateId: string
): `/app/automations/new?template=${string}` {
  return `/app/automations/new?template=${templateId}`;
}

/** The new-task form, filled from a copy of the task. */
export function duplicateScheduledTaskHref(
  taskId: string
): `/app/automations/new?duplicate=${string}` {
  return `/app/automations/new?duplicate=${encodeURIComponent(taskId)}`;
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

/** A new chat with a request to create a task in its composer, not sent,
 * or null when session storage refuses the request. The chat agent creates
 * the task with its schedule tools, after the user approves the card. Call
 * it on the click: it keeps the request in session storage
 * (`handOffChatPrompt`), never in the URL. */
export function handOffScheduledTaskToChat(
  message: string
): `/app?${string}` | null {
  const id = handOffChatPrompt(message);
  return id
    ? routeWithQuery("/app", { [SEARCH_PARAM_NAMES.PROMPT_HANDOFF]: id })
    : null;
}
