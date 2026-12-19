import type {
  AdvancedPayload,
  SchedulePreviewRequest,
  ActionSettings,
  ScheduledTaskCreate,
  ScheduledTaskDetail as ApiScheduledTaskDetail,
  ScheduledTaskListItem as ApiScheduledTaskListItem,
  ScheduledTaskPatch,
  TaskActionView,
} from "@onyx-ai/shared/api";
import type {
  ConnectionState,
  IntegrationKind,
  LinkValue,
  EffectivePolicy,
} from "@/lib/integrations/types";
/**
 * Shared types for the Scheduled Tasks feature.
 *
 * These mirror the backend Pydantic models defined in
 * ``backend/onyx/server/features/scheduled_tasks/api.py``.
 */

export type ScheduledTaskStatus = "ACTIVE" | "PAUSED" | "COMPLETED";

export type ScheduledTaskRunStatus =
  | "QUEUED"
  | "RUNNING"
  | "SUCCEEDED"
  | "FAILED"
  | "SKIPPED"
  | "AWAITING_APPROVAL"
  | "CANCELLED";

export type ScheduledTaskTriggerSource = "SCHEDULED" | "MANUAL_RUN_NOW";

export type EditorMode = "interval" | "daily_weekly" | "advanced";

export type IntervalUnit = "minutes" | "hours" | "days";

export interface IntervalPayload {
  unit: IntervalUnit;
  every: number;
  time_of_day?: string | null; // "HH:MM" — required when unit=days
}

export interface DailyWeeklyPayload {
  time_of_day: string; // "HH:MM"
  weekdays: number[];
}

export type EditorPayload =
  | IntervalPayload
  | DailyWeeklyPayload
  | AdvancedPayload;

export interface EditorState {
  mode: EditorMode;
  payload: EditorPayload;
}

export interface ScheduledRunSummary {
  id: string;
  status: ScheduledTaskRunStatus;
  trigger_source: ScheduledTaskTriggerSource;
  started_at: string;
  finished_at: string | null;
  chat_session_id: string | null;
  summary: string | null;
  skip_reason: string | null;
  error_class: string | null;
  revision: number;
  viewed_revision: number | null;
}

/** Why a run cannot use an integration of the task now. Sign-in problems
 * skip the runs; the others let a run go on without the integration. */
export type TaskIntegrationProblemKind =
  | "needs_sign_in"
  | "needs_admin"
  | "no_access"
  | "removed";

export interface TaskIntegrationProblem {
  /** Null for an integration that was deleted. */
  integration_id: number | null;
  name: string;
  kind: TaskIntegrationProblemKind;
  /** The record of a deleted integration, which the owner removes from the
   * task; null for the other kinds. */
  removed_id?: number | null;
}

/** The fields of a task response that the UI types more narrowly than the
 * generated schema. */
interface TaskViewOverrides {
  editor_mode: EditorMode;
  last_run: ScheduledRunSummary | null;
}

export type ScheduledTaskListItem = Omit<
  ApiScheduledTaskListItem,
  keyof TaskViewOverrides
> &
  TaskViewOverrides;

export type ScheduledTaskDetail = Omit<
  ApiScheduledTaskDetail,
  keyof TaskViewOverrides | "editor_state" | "integrations"
> &
  TaskViewOverrides & {
    /** The editor mode and payload of the rule; null when the editor cannot
     * show it. */
    editor_state: EditorState | null;
    integrations: TaskIntegrationLink[];
  };

export type ScheduledTaskCreateBody = Omit<
  ScheduledTaskCreate,
  "status" | "run_immediately" | "integrations"
> &
  Partial<Pick<ScheduledTaskCreate, "status" | "run_immediately">> & {
    integrations?: TaskIntegrationLink[];
  };

/** `persona_id` and `model_configuration_id` change only when sent; null
 * sets the default. */
export type ScheduledTaskPatchBody = Omit<
  ScheduledTaskPatch,
  "integrations"
> & {
  integrations?: TaskIntegrationLink[];
};

export type SchedulePreviewBody = Omit<
  SchedulePreviewRequest,
  "editor_payload"
> & { editor_payload: EditorPayload };

export interface ScheduledTaskListResponse {
  items: ScheduledTaskListItem[];
}

export type TaskActionSettings = Pick<ActionSettings, "default" | "actions">;

/** An integration the task uses, with its action settings. */
export interface TaskIntegrationLink {
  integration_id: number;
  action_settings: TaskActionSettings;
}

export type { TaskActionView };

/** An integration a task can use; mirrors ``TaskIntegrationView`` in the
 * backend. */
export interface TaskIntegrationView {
  id: number;
  name: string;
  kind: IntegrationKind;
  status: {
    state: ConnectionState;
    reason: string | null;
  };
  actions: TaskActionView[];
  /** The task uses the integration. */
  enabled: boolean;
  /** The stored settings of the task; null when not enabled. */
  action_settings: TaskActionSettings | null;
  /** False: a run does not use the integration now. The task keeps its
   * settings. */
  runnable: boolean;
}
