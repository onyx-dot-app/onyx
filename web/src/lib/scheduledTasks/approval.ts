import type { Skill } from "@/lib/skills/types";
import { SCHEDULE_TOOLS } from "@onyx-ai/shared/utils";

/** An integration that a new task gets. */
export interface ScheduledTaskApprovalIntegration {
  id: number;
  name: string;
  /** An `ExternalAppType`; a type that this client does not know gets the
   * generic logo. */
  app_type: string | null;
  needs_sign_in: boolean;
}

/** A skill that a run gets, with the fields that pick its icon. */
export type ScheduledTaskApprovalSkill = Pick<
  Skill,
  "id" | "name" | "source"
> & { description: string | null };

/**
 * The approval request arguments of a scheduled task that the agent wants to
 * create, or a paused task that it wants to turn on again, from
 * the approval payload models in `backend/onyx/scheduled_tasks/models.py`.
 * The fields describe the task as it will run. A null list is a list that the
 * server could not read.
 */
interface ScheduledTaskApprovalFields {
  name: string;
  prompt: string;
  /** The server's description of the schedule, in the task time zone. */
  schedule: string;
  /** IANA name of the task time zone. */
  timezone: string;
  /** ISO 8601 instants of the next runs. */
  next_runs: string[];
  integrations: ScheduledTaskApprovalIntegration[] | null;
  skills: ScheduledTaskApprovalSkill[] | null;
}

export type ScheduledTaskApproval = ScheduledTaskApprovalFields &
  (
    | { kind: "scheduled_task_create" }
    | { kind: "scheduled_task_resume"; task_id: string }
  );

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function isOptionalString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isIntegration(
  value: unknown
): value is ScheduledTaskApprovalIntegration {
  return (
    isRecord(value) &&
    isCount(value.id) &&
    typeof value.name === "string" &&
    isOptionalString(value.app_type) &&
    typeof value.needs_sign_in === "boolean"
  );
}

function isSkill(value: unknown): value is ScheduledTaskApprovalSkill {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    typeof value.name === "string" &&
    isOptionalString(value.description) &&
    (value.source === "builtin" || value.source === "custom")
  );
}

function isInstant(value: unknown): value is string {
  return typeof value === "string" && !Number.isNaN(Date.parse(value));
}

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function isTimeZone(value: unknown): value is string {
  if (typeof value !== "string") return false;
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: value });
    return true;
  } catch {
    return false;
  }
}

/**
 * Whether an approval request is a valid `scheduled_task_create` payload of a
 * built-in create tool or a `scheduled_task_resume` payload of a built-in
 * update tool. The tool name identifies the request, because the arguments of
 * an integration tool can have any shape. The chat shows any other request as
 * the generic payload.
 */
export function isScheduledTaskApproval(
  toolName: string,
  value: unknown
): value is ScheduledTaskApproval {
  const tool = SCHEDULE_TOOLS.get(toolName);
  return (
    isRecord(value) &&
    ((value.kind === "scheduled_task_create" && tool === "create") ||
      (value.kind === "scheduled_task_resume" &&
        tool === "update" &&
        typeof value.task_id === "string" &&
        UUID_PATTERN.test(value.task_id))) &&
    typeof value.name === "string" &&
    typeof value.prompt === "string" &&
    typeof value.schedule === "string" &&
    isTimeZone(value.timezone) &&
    Array.isArray(value.next_runs) &&
    value.next_runs.every(isInstant) &&
    (value.integrations === null ||
      (Array.isArray(value.integrations) &&
        value.integrations.every(isIntegration))) &&
    (value.skills === null ||
      (Array.isArray(value.skills) && value.skills.every(isSkill)))
  );
}
