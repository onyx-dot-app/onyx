import type { MockRun, WorkspaceSeedState } from "@onyx-ai/shared/api";
import type {
  ScheduledTaskDetail,
  ScheduledRunSummary,
  ScheduledTaskListItem,
} from "@/lib/scheduledTasks/types";

type ExampleTask = ScheduledTaskDetail & ScheduledTaskListItem;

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
  const status =
    task.status === "COMPLETED"
      ? task.status
      : example.state === "Paused" ||
          workspace.profiles.automations === "restricted"
        ? "PAUSED"
        : example.state === "Ready"
          ? "ACTIVE"
          : task.status;
  const next = status === "ACTIVE" ? nextRun : null;
  const latest = workspace.runs.find((run) => run.task_id === task.id);
  return {
    ...task,
    name: example.title,
    prompt: example.detail,
    status,
    next_run_at: next,
    next_runs: next ? [next] : [],
    last_run: latest
      ? report(latest)
      : task.last_run?.status === "SUCCEEDED"
        ? {
            ...task.last_run,
            chat_session_id: workspace.run_chats[task.id] ?? null,
          }
        : task.last_run,
    unviewed_run_count: latest ? 0 : task.unviewed_run_count,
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
