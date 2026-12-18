import type { MockRun, WorkspaceSeedState } from "@onyx-ai/shared/api";
import type {
  ScheduledTaskDetail,
  ScheduledRunStatus,
  ScheduledRunSummary,
  ScheduledTaskListItem,
} from "@/lib/scheduledTasks/types";

type ExampleTask = ScheduledTaskDetail & ScheduledTaskListItem;
const outcomes = new Map<string, ScheduledRunStatus>([
  ["Queued", "QUEUED"],
  ["Running", "RUNNING"],
  ["Awaiting approval", "AWAITING_APPROVAL"],
  ["Succeeded", "SUCCEEDED"],
  ["Rejected", "CANCELLED"],
  ["Cancelled", "CANCELLED"],
  ["Failed", "FAILED"],
]);

function report(run: MockRun): ScheduledRunSummary {
  return {
    id: run.chat_session_id,
    status: "SUCCEEDED",
    trigger_source: "MANUAL_RUN_NOW",
    started_at: run.started_at,
    finished_at: run.finished_at,
    chat_session_id: run.chat_session_id,
    summary: run.summary,
    error_detail: null,
    error_class: null,
    skip_reason: null,
    revision: 1,
    viewed_revision: 1,
  };
}

export function recordedTask(
  task: ExampleTask,
  workspace: WorkspaceSeedState,
  nextRun = task.next_run_at
): ExampleTask {
  const example = workspace.records.find(
    (row) => row.scope === "automations" && row.id === task.id
  );
  if (!example) return task;
  const paused = example.state === "Paused" || example.state === "Restricted";
  const status =
    task.status === "COMPLETED" ? "COMPLETED" : paused ? "PAUSED" : "ACTIVE";
  const next = status === "ACTIVE" ? nextRun : null;
  const latest = workspace.runs.find((run) => run.task_id === task.id);
  return {
    ...task,
    status,
    next_run_at: next,
    next_runs: next ? [next] : [],
    last_run: latest
      ? report(latest)
      : seededRun(task, example, workspace.run_chats[task.id]),
    unviewed_run_count: latest ? 0 : task.unviewed_run_count,
  };
}

function seededRun(
  task: ExampleTask,
  example: WorkspaceSeedState["records"][number],
  chatId: string | undefined
): ExampleTask["last_run"] {
  const prior = task.last_run;
  const status = outcomes.get(example.state) ?? prior?.status;
  if (!status) return null;
  const finished = ["FAILED", "SUCCEEDED", "CANCELLED"].includes(status);
  const started = prior?.started_at ?? task.updated_at;
  const index = Number(task.id.split("-").at(-1));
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
    ...next,
    chat_session_id: status === "SUCCEEDED" ? (chatId ?? null) : null,
  };
}

export function recordedRuns(
  task: ScheduledTaskDetail,
  chatIds: WorkspaceSeedState["run_chats"] = {},
  large = false,
  reports: readonly MockRun[] = []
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
      chat_session_id: failed ? null : (chatIds[task.id] ?? null),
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
  const actual = reports.filter((run) => run.task_id === task.id).map(report);
  return actual.length ? [...actual, ...history.slice(1)] : history;
}
