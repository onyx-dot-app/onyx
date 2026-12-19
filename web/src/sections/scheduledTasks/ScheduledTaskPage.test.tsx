import { SeedContext } from "@/lib/dev/hooks";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { headerActionNames, headerActions } from "@tests/setup/detailHeader";
import ScheduledTaskPage from "@/sections/scheduledTasks/ScheduledTaskPage";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useSearchParams: () => mockSearchParams,
}));
let mockSearchParams = new URLSearchParams();
beforeEach(() => {
  mockSearchParams = new URLSearchParams();
});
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
    persona_id: null,
    model_configuration_id: null,
    model_name: null,
    status,
    next_run_at: null,
    next_runs: [],
    pending_dispatch_at: null,
    last_run: null,
    integrations: [],
    integration_problems: [],
    human_readable_schedule: "Once on Jan 5, 2026 at 9:00 AM",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

it.each([
  ["ACTIVE", "Pause"],
  ["PAUSED", "Resume"],
] as const)(
  "offers the right menu item for a %s task",
  async (status, item) => {
    const user = setupUser();
    mockTask = task(status);
    render(<ScheduledTaskPage taskId="task" />);

    expect(screen.queryByText("Paused") !== null).toBe(status === "PAUSED");
    await user.click(screen.getByRole("button", { name: "More actions" }));
    expect(await screen.findByRole("menuitem", { name: item })).toBeVisible();
  }
);

it("shows the next run in the time zone of the task and names the zone", () => {
  mockSearchParams = new URLSearchParams("tab=overview");
  mockTask = {
    ...task("ACTIVE"),
    timezone: "Asia/Tokyo",
    next_run_at: "2026-12-07T17:00:00Z",
  };
  render(<ScheduledTaskPage taskId="task" />);

  expect(
    screen.getByText(/^Dec 8, 2026, 2:00\sAM · Asia\/Tokyo$/)
  ).toBeInTheDocument();
});

it("shows Completed and offers Duplicate but no Pause or Resume for a completed task", async () => {
  const user = setupUser();
  mockTask = task("COMPLETED");
  render(<ScheduledTaskPage taskId="task" />);

  expect(screen.getByText("Completed")).toBeInTheDocument();
  expect(headerActionNames()).toEqual([
    "Edit automation",
    "Delete automation",
    "Run once",
    "More actions",
  ]);
  await user.click(screen.getByRole("button", { name: "More actions" }));
  const duplicate = await screen.findByRole("menuitem", { name: "Duplicate" });
  expect(
    screen.queryByRole("menuitem", { name: /Pause|Resume/ })
  ).not.toBeInTheDocument();
  await user.click(duplicate);
  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/app/automations/new?duplicate=task"
    )
  );
});

it("has the gear, the trash and Run once, with Pause in the menu at the end", () => {
  mockTask = task("ACTIVE");
  render(<ScheduledTaskPage taskId="task" />);

  expect(headerActionNames()).toEqual([
    "Edit automation",
    "Delete automation",
    "Run once",
    "More actions",
  ]);
  expect(headerActions()[0]).toHaveAttribute(
    "href",
    expect.stringContaining("task")
  );
});

it("distinguishes a failed demo workspace from a removed automation", () => {
  const page = (workspaceFailed: boolean) => (
    <SeedContext.Provider value={{ workspaceFailed }}>
      <ScheduledTaskPage taskId="dev-task-0" />
    </SeedContext.Provider>
  );
  const view = render(page(true));
  expect(screen.getByText("Could not load this automation.")).toBeVisible();
  view.rerender(page(false));
  expect(screen.getByText(/This automation was deleted/)).toBeVisible();
});
