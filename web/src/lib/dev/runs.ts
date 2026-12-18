import type { WorkspaceSeedState } from "@onyx-ai/shared/api";
import type {
  ScheduledTaskDetail,
  ScheduledRunStatus,
  ScheduledRunSummary,
  ScheduledTaskListItem,
} from "@/lib/scheduledTasks/types";

type ExampleTask = ScheduledTaskDetail & ScheduledTaskListItem;
const outcomes: Record<string, ScheduledRunStatus> = {
  Queued: "QUEUED",
  Running: "RUNNING",
  "Awaiting approval": "AWAITING_APPROVAL",
  Succeeded: "SUCCEEDED",
  Rejected: "CANCELLED",
  Cancelled: "CANCELLED",
  Failed: "FAILED",
};

export function recordedTask(
  task: ExampleTask,
  workspace: WorkspaceSeedState
): ExampleTask {
  const example = workspace.records.find(
    (row) => row.scope === "automations" && row.id === task.id
  );
  if (!example) return task;
  const paused = example.state === "Paused" || example.state === "Restricted";
  const status = outcomes[example.state];
  if (!status)
    return {
      ...task,
      status: paused ? "PAUSED" : "ACTIVE",
      next_run_at: paused ? null : task.next_run_at,
    };
  const finished = ["FAILED", "SUCCEEDED", "CANCELLED"].includes(status);
  const started = task.last_run?.started_at ?? task.updated_at;
  const prior = task.last_run;
  const index = Number(task.id.split("-").at(-1));
  const chat =
    status === "SUCCEEDED" && workspace.run_chats.length
      ? (workspace.run_chats[index % workspace.run_chats.length] ?? null)
      : null;
  const next =
    prior?.status === status
      ? prior
      : {
          id: `dev-run-${index}`,
          status,
          trigger_source: "MANUAL_RUN_NOW" as const,
          started_at: started,
          finished_at: finished ? started : null,
          summary: example.detail,
          skip_reason: null,
          error_class: status === "FAILED" ? "ConnectionError" : null,
          revision: 1,
          viewed_revision: null,
        };
  return {
    ...task,
    status:
      task.status === "COMPLETED" && status === "SUCCEEDED"
        ? "COMPLETED"
        : "ACTIVE",
    last_run: { ...next, chat_session_id: chat },
  };
}

export function recordedRuns(
  task: ScheduledTaskDetail,
  chatIds: readonly string[] = [],
  large = false
): ScheduledRunSummary[] {
  const latest = task.last_run;
  if (!latest) return [];
  const history: ScheduledRunSummary[] = [
    {
      ...latest,
      error_detail: latest.status === "FAILED" ? latest.summary : null,
    },
  ];
  for (let i = 1; i <= (large ? 40 : 4); i++) {
    const start = Date.parse(latest.started_at) - i * 86400000;
    const failed = i % 3 === 0;
    history.push({
      ...latest,
      id: `dev-run-${task.id.slice(9)}${String(i).padStart(3, "0")}`,
      status: failed ? "FAILED" : "SUCCEEDED",
      trigger_source: "SCHEDULED",
      started_at: new Date(start).toISOString(),
      finished_at: new Date(start + 42000).toISOString(),
      chat_session_id:
        failed || !chatIds.length
          ? null
          : (chatIds[(i - 1) % chatIds.length] ?? null),
      summary: failed
        ? "The data source was unavailable."
        : "Review complete. Open the saved report for details.",
      error_detail: failed
        ? "Connection timed out. No changes were made."
        : null,
      error_class: failed ? "ConnectionError" : null,
      skip_reason: null,
      viewed_revision: latest.revision,
    });
  }
  return history;
}
