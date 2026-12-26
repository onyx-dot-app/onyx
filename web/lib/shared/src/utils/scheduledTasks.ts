export type ScheduleToolKind =
  | "create"
  | "update"
  | "delete"
  | "list"
  | "runNow";

/** The built-in scheduled task tools of both tool families, by the name the
 *  model calls (backend
 *  `tools/tool_implementations/scheduled_tasks/shapes.py:SCHEDULE_TOOL_NAMES`).
 *  Integration tools use qualified names, so a name here identifies a
 *  built-in tool. */
export const SCHEDULE_TOOLS: ReadonlyMap<string, ScheduleToolKind> = new Map([
  ["CronCreate", "create"],
  ["CronList", "list"],
  ["CronDelete", "delete"],
  ["automations_create", "create"],
  ["automations_update", "update"],
  ["automations_peek", "list"],
  ["automations_run_now", "runNow"],
]);
