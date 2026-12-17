import { render, screen, setupUser } from "@tests/setup/test-utils";
import ScheduledTasksPage from "@/sections/scheduledTasks/ScheduledTasksPage";
import { useScheduledTasks } from "@/lib/scheduledTasks/hooks";
import type { ScheduledTaskListItem } from "@/lib/scheduledTasks/types";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
}));
jest.mock("@/lib/scheduledTasks/hooks", () => ({
  ...jest.requireActual("@/lib/scheduledTasks/hooks"),
  useScheduledTasks: jest.fn(),
}));

function task(
  name: string,
  status: ScheduledTaskListItem["status"]
): ScheduledTaskListItem {
  return {
    id: name,
    name,
    human_readable_schedule: "Every day at 9:00 AM",
    rrule: "DTSTART:20260105T090000\nRRULE:FREQ=DAILY",
    timezone: "UTC",
    cron_expression: null,
    editor_mode: "daily_weekly",
    editor_state: null,
    status,
    next_run_at: null,
    last_run: null,
    unviewed_run_count: 0,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

beforeEach(() => {
  jest.mocked(useScheduledTasks).mockReturnValue({
    data: { items: [task("Digest", "ACTIVE"), task("Recap", "PAUSED")] },
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  } as unknown as ReturnType<typeof useScheduledTasks>);
});

it("lists the user's tasks, then the suggestions", () => {
  render(<ScheduledTasksPage />);

  const mine = screen.getByRole("region", { name: "Your Automations" });
  expect(mine).toHaveTextContent("Digest");
  expect(mine).toHaveTextContent("Recap");
  expect(mine).toHaveTextContent("Paused");
  expect(screen.getByRole("region", { name: "Suggested" })).toHaveTextContent(
    "Industry news"
  );
  expect(screen.getByRole("link", { name: "New Automation" })).toHaveAttribute(
    "href",
    "/app/automations/new"
  );
});

it("filters the tasks and the suggestions by the search", async () => {
  const user = setupUser();
  render(<ScheduledTasksPage />);

  await user.type(screen.getByRole("searchbox"), "news");

  expect(
    screen.queryByRole("region", { name: "Your Automations" })
  ).not.toBeInTheDocument();
  const suggested = screen.getByRole("region", { name: "Suggested" });
  expect(suggested).toHaveTextContent("Industry news");
  expect(suggested).not.toHaveTextContent("Morning briefing");
});

it("shows how the last run went and marks new results", () => {
  const failed: ScheduledTaskListItem = {
    ...task("Digest", "ACTIVE"),
    last_run: {
      id: "run-1",
      status: "FAILED",
      trigger_source: "SCHEDULED",
      started_at: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
      finished_at: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
      chat_session_id: null,
      summary: null,
      skip_reason: null,
      error_class: null,
      revision: 1,
      viewed_revision: null,
    },
    unviewed_run_count: 1,
  };
  jest.mocked(useScheduledTasks).mockReturnValue({
    data: { items: [failed, task("Recap", "PAUSED")] },
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  } as unknown as ReturnType<typeof useScheduledTasks>);

  render(<ScheduledTasksPage />);

  const mine = screen.getByRole("region", { name: "Your Automations" });
  expect(mine).toHaveTextContent("Failed · 2h ago");
  expect(screen.getAllByRole("img", { name: "New results" })).toHaveLength(1);
});
