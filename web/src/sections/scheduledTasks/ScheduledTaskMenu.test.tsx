import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { useScheduledTasks } from "@/lib/scheduledTasks/hooks";
import ScheduledTasksSidebarContent from "@/sections/scheduledTasks/ScheduledTasksSidebarContent";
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

jest.mock("@/lib/sidebar/hooks", () => ({
  useScheduledRunTaskId: () => undefined,
}));
jest.mock("@/lib/scheduledTasks/hooks", () => ({
  ...jest.requireActual("@/lib/scheduledTasks/hooks"),
  useScheduledTasks: jest.fn(),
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
    dispatch_offset_seconds: 0,
    last_run: null,
    integrations: [],
    integration_problems: [],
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
      "This automation has no more runs, so it is completed."
    )
  );
  expect(success).not.toHaveBeenCalledWith("Automation resumed.");
});

it("keeps the unread task's menu trigger revealed until the menu closes", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const taskList = {
    data: { items: [{ ...task("PAUSED"), unviewed_run_count: 1 }] },
    error: undefined,
    isLoading: false,
    isValidating: false,
    mutate: jest.fn(),
  };
  jest.mocked(useScheduledTasks).mockReturnValue(taskList);
  const { rerender } = render(<ScheduledTasksSidebarContent />);

  const row = screen.getByTestId("ScheduledTaskRow");
  const trigger = screen.getByRole("button", { name: "Actions for Digest" });
  await user.click(trigger);
  const runOnce = await screen.findByRole("menuitem", { name: "Run once" });
  await user.hover(runOnce);

  expect(row).toHaveAttribute("data-interaction", "hover");

  jest.mocked(useScheduledTasks).mockReturnValue({
    ...taskList,
    data: { items: [{ ...task("PAUSED"), unviewed_run_count: 0 }] },
  });
  rerender(<ScheduledTasksSidebarContent />);
  expect(screen.getByRole("menuitem", { name: "Run once" })).toBe(runOnce);
  expect(trigger).toHaveAttribute("aria-expanded", "true");

  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  expect(row).not.toHaveAttribute("data-interaction");
  expect(
    await screen.findByTestId("confirm-delete-scheduled-task")
  ).toBeInTheDocument();
});
