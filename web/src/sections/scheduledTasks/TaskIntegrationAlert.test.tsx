import { render, screen } from "@tests/setup/test-utils";
import TaskIntegrationAlert from "@/sections/scheduledTasks/TaskIntegrationAlert";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import type { TaskIntegrationProblem } from "@/lib/scheduledTasks/taskTypes";

function task(problems: TaskIntegrationProblem[]): ScheduledTaskDetail {
  return {
    id: "task-1",
    name: "Digest",
    prompt: "Summarize",
    rrule: "DTSTART:20260101T000000\nRRULE:FREQ=HOURLY",
    timezone: "UTC",
    cron_expression: null,
    editor_mode: "interval",
    editor_state: null,
    status: "ACTIVE",
    next_run_at: null,
    next_runs: [],
    last_run: null,
    integrations: [],
    integration_problems: problems,
    human_readable_schedule: "Every hour",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

it.each<[string, TaskIntegrationProblem, string, string]>([
  [
    "sign-in",
    { integration_id: 4, name: "Linear", kind: "needs_sign_in" },
    "A run that uses these integrations waits until they work",
    "Linear needs sign-in.",
  ],
  [
    "no-access",
    { integration_id: 5, name: "Notion", kind: "no_access" },
    "A run that uses these integrations waits until they work",
    "Notion is no longer available to you.",
  ],
  [
    "removed",
    { integration_id: null, name: "Asana", kind: "removed", removed_id: 3 },
    "Runs go on without these integrations",
    "Asana was deleted.",
  ],
])("names a %s problem and links to the editor", (_, problem, title, line) => {
  render(<TaskIntegrationAlert task={task([problem])} />);
  expect(screen.getByText(title)).toBeVisible();
  expect(screen.getByText(line)).toBeVisible();
  expect(screen.getByRole("link", { name: "Fix in editor" })).toHaveAttribute(
    "href",
    "/app/scheduled-tasks/task-1/edit"
  );
});

it("shows nothing for a task whose integrations work", () => {
  const { container } = render(<TaskIntegrationAlert task={task([])} />);
  expect(container).toBeEmptyDOMElement();
});
