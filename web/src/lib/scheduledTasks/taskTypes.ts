import type {
  AdvancedPayload,
  RunSummary,
  ScheduledTaskCreate,
  ScheduledTaskListItem as TaskListView,
  ScheduledTaskPatch,
  SchedulePreviewRequest,
  ActionSettings,
  TaskActionView,
  TaskPage,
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
  /** The version of the task's page that the run published; null for a run
   * that published none, and for a task without a page. */
  published_page_version?: RunSummary["published_page_version"];
  /** The revision of the run's last write to the saved data of the task's
   * page. Null for a run that made none. */
  page_data_revision?: RunSummary["page_data_revision"];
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

export interface ScheduledTaskListItem {
  id: string;
  name: string;
  prompt: string;
  /** What the owner picked with `/` in the prompt. */
  mentions: TaskListView["mentions"];
  /** The schedule in words, in the task time zone. */
  human_readable_schedule: string;
  /** RFC 5545 rule: a DTSTART line with a local time, then RRULE lines. */
  rrule: string;
  /** IANA name of the time zone of the rule's local times. */
  timezone: string;
  /** Null when the rule has no cron form. */
  cron_expression: string | null;
  editor_mode: EditorMode;
  /** The editor mode and payload of the rule; null when the editor cannot
   * show it. */
  editor_state: TaskListView["editor_state"];
  status: ScheduledTaskStatus;
  next_run_at: string | null;
  last_run: ScheduledRunSummary | null;
  /** The hosted page that the task refreshes; null for none. */
  page?: TaskPage | null;
  unviewed_run_count: number;
  created_at: string;
  updated_at: string;
}

export interface ScheduledTaskDetail {
  id: string;
  name: string;
  prompt: string;
  /** What the owner picked with `/` in the prompt. */
  mentions: TaskListView["mentions"];
  /** The schedule in words, in the task time zone. */
  human_readable_schedule: string;
  /** RFC 5545 rule: a DTSTART line with a local time, then RRULE lines. */
  rrule: string;
  /** IANA name of the time zone of the rule's local times. */
  timezone: string;
  /** Null when the rule has no cron form. */
  cron_expression: string | null;
  editor_mode: EditorMode;
  /** The editor mode and payload of the rule; null when the editor cannot
   * show it. */
  editor_state: EditorState | null;
  status: ScheduledTaskStatus;
  next_run_at: string | null;
  next_runs: string[];
  /** When the dispatcher starts the next run; null when none is pending. */
  pending_dispatch_at: string | null;
  last_run: ScheduledRunSummary | null;
  /** The hosted page that the task refreshes; null for none. */
  page?: TaskPage | null;
  integration_problems: TaskIntegrationProblem[];
  integrations: TaskIntegrationLink[];
  created_at: string;
  updated_at: string;
}

export interface ScheduledTaskCreateBody {
  name: string;
  prompt: string;
  mentions?: ScheduledTaskCreate["mentions"];
  editor_mode: EditorMode;
  editor_payload: EditorPayload;
  timezone: string;
  status?: Exclude<ScheduledTaskStatus, "COMPLETED">;
  run_immediately?: boolean;
  integrations?: TaskIntegrationLink[];
  /** The hosted page that the task refreshes. */
  page_id?: ScheduledTaskCreate["page_id"];
}

export type SchedulePreviewBody = Omit<
  SchedulePreviewRequest,
  "editor_payload"
> & { editor_payload: EditorPayload };

export interface ScheduledTaskPatchBody {
  name?: string;
  prompt?: string;
  mentions?: ScheduledTaskPatch["mentions"];
  editor_mode?: EditorMode;
  editor_payload?: EditorPayload;
  timezone?: string;
  status?: Exclude<ScheduledTaskStatus, "COMPLETED">;
  integrations?: TaskIntegrationLink[];
  /** Changes the page only when present: null removes it. */
  page_id?: ScheduledTaskPatch["page_id"];
}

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
