import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import ScheduledTaskMenu from "@/sections/scheduledTasks/ScheduledTaskMenu";
import { updateScheduledTask } from "@/lib/scheduledTasks/svc";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
}));
jest.mock("@/lib/scheduledTasks/svc", () => ({
  updateScheduledTask: jest.fn(),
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

async function openMenu(status: ScheduledTaskDetail["status"]) {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(
    <ScheduledTaskMenu task={{ ...task(status), unviewed_run_count: 0 }} />
  );
  await user.click(screen.getByRole("button", { name: "Actions for Digest" }));
  await screen.findByRole("menuitem", { name: /Run once/ });
  return user;
}

it("offers Pause for an active task", async () => {
  await openMenu("ACTIVE");

  expect(screen.getByRole("menuitem", { name: /Pause/ })).toBeInTheDocument();
});

it("offers no Pause or Resume for a completed task", async () => {
  await openMenu("COMPLETED");

  expect(
    screen.queryByRole("menuitem", { name: /Pause|Resume/ })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("menuitem", { name: /Edit/ })).toBeInTheDocument();
});

it("says that a resumed task whose rule has ended is completed", async () => {
  const success = jest.spyOn(toast, "success");
  jest.mocked(updateScheduledTask).mockResolvedValue(task("COMPLETED"));
  const user = await openMenu("PAUSED");

  await user.click(screen.getByRole("menuitem", { name: /Resume/ }));

  await waitFor(() =>
    expect(success).toHaveBeenCalledWith(
      "This task has no more runs, so it is completed."
    )
  );
  expect(success).not.toHaveBeenCalledWith("Task resumed.");
});
