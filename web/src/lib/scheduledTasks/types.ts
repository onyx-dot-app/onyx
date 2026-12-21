import type {
  ScheduledRunSummary as BaseScheduledRunSummary,
  ScheduledTaskRunStatus,
  ScheduledTaskTriggerSource,
} from "@/lib/scheduledTasks/taskTypes";

export type {
  ScheduledTaskDetail,
  ScheduledTaskListItem,
  ScheduledTaskListResponse,
} from "@/lib/scheduledTasks/taskTypes";

export type ScheduledRunStatus = ScheduledTaskRunStatus;

export interface ScheduledRunContext {
  run_id: string;
  task_id: string;
  task_name: string;
  status: ScheduledRunStatus;
  trigger_source: ScheduledTaskTriggerSource;
  started_at: string;
  finished_at: string | null;
  revision: number;
  viewed_revision: number | null;
}

export interface ScheduledRunSummary extends BaseScheduledRunSummary {
  /** Why the run failed or stopped, in words the owner can read. */
  error_detail: string | null;
}

export interface ScheduledRunListResponse {
  items: ScheduledRunSummary[];
  next_cursor: string | null;
}
