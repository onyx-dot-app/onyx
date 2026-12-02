import { render, screen } from "@tests/setup/test-utils";
import ScheduledTaskPage from "@/sections/scheduledTasks/ScheduledTaskPage";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
}));
jest.mock("@/sections/scheduledTasks/ScheduledRunHistory", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/sections/scheduledTasks/TaskActionPoliciesSummary", () => ({
  __esModule: true,
  default: () => null,
}));
let mockTask: ScheduledTaskDetail;
jest.mock("swr", () => ({
  ...jest.requireActual("swr"),
  __esModule: true,
  default: () => ({ data: mockTask, error: undefined, isLoading: false }),
}));

function task(status: ScheduledTaskDetail["status"]): ScheduledTaskDetail {
  return {
    id: "task",
    name: "Digest",
    prompt: "Summarize",
    rrule: "DTSTART:20260105T090000\nRRULE:FREQ=DAILY;UNTIL=20260105T090000",
    timezone: "UTC",
    cron_expression: null,
    editor_mode: "daily_weekly",
    editor_state: null,
    status,
    next_run_at: null,
    next_runs: [],
    last_run: null,
    integrations: [],
    human_readable_schedule: "Once on Jan 5, 2026 at 9:00 AM",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

it("offers Run on schedule for an active task", () => {
  mockTask = task("ACTIVE");
  render(<ScheduledTaskPage taskId="task" />);

  expect(
    screen.getByRole("switch", { name: "Run Digest on schedule" })
  ).toBeInTheDocument();
});

it("shows Completed in place of Run on schedule for a completed task", () => {
  mockTask = task("COMPLETED");
  render(<ScheduledTaskPage taskId="task" />);

  expect(
    screen.queryByRole("switch", { name: "Run Digest on schedule" })
  ).not.toBeInTheDocument();
  expect(screen.getByText("Completed")).toBeInTheDocument();
});
