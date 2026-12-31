import { useEffect } from "react";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { useScheduledTasks } from "@/lib/scheduledTasks/hooks";
import ScheduledTasksSidebarContent from "@/sections/scheduledTasks/ScheduledTasksSidebarContent";
import ScheduledTaskMenu from "@/sections/scheduledTasks/ScheduledTaskMenu";
import { FetchError } from "@/lib/fetcher";
import {
  listScheduledTaskRuns,
  runScheduledTaskNow,
  updateScheduledTask,
} from "@/lib/scheduledTasks/svc";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import {
  UnsavedChangesNavigationProvider,
  useUnsavedChangesNavigation,
} from "@/providers/UnsavedChangesNavigationProvider";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
}));
jest.mock("@/lib/scheduledTasks/svc", () => ({
  listScheduledTaskRuns: jest.fn(),
  runScheduledTaskNow: jest.fn(),
  updateScheduledTask: jest.fn(),
}));

jest.mock("@/lib/sidebar/hooks", () => ({
  useScheduledRunTaskId: () => undefined,
}));
jest.mock("@/lib/scheduledTasks/hooks", () => ({
  ...jest.requireActual("@/lib/scheduledTasks/hooks"),
  revalidateScheduledRunViews: jest.fn().mockResolvedValue(undefined),
  useScheduledTasks: jest.fn(),
}));

function task(status: ScheduledTaskDetail["status"]): ScheduledTaskDetail {
  return {
    id: "task",
    name: "Digest",
    prompt: "Summarize",
    mentions: [],
    rrule: "DTSTART:20260105T090000\nRRULE:FREQ=DAILY;UNTIL=20260105T090000",
    timezone: "UTC",
    cron_expression: null,
    editor_mode: "daily_weekly",
    editor_state: null,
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

async function openMenu(status: ScheduledTaskDetail["status"]) {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(
    <ScheduledTaskMenu task={{ ...task(status), unviewed_run_count: 0 }} />
  );
  await user.click(screen.getByRole("button", { name: "Actions for Digest" }));
  await screen.findByRole("menuitem", { name: /Run once/ });
  return user;
}

it("asks the open form before Duplicate leaves its unsaved changes", async () => {
  const guard = jest.fn();
  function DirtyForm() {
    const { registerGuard } = useUnsavedChangesNavigation();
    useEffect(() => registerGuard(guard), [registerGuard]);
    return null;
  }
  window.history.replaceState(null, "", "/app/automations/new");
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(
    <UnsavedChangesNavigationProvider>
      <DirtyForm />
      <ScheduledTaskMenu task={{ ...task("ACTIVE"), unviewed_run_count: 0 }} />
    </UnsavedChangesNavigationProvider>
  );
  await user.click(screen.getByRole("button", { name: "Actions for Digest" }));
  await user.click(await screen.findByRole("menuitem", { name: /Duplicate/ }));

  expect(guard).toHaveBeenCalledTimes(1);
  expect(window.location.search).toBe("");
});

const GONE_PAGE = { artifact_id: "page", name: null, available: false };

async function openMenuOf(task: ScheduledTaskDetail) {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(<ScheduledTaskMenu task={{ ...task, unviewed_run_count: 0 }} />);
  await user.click(screen.getByRole("button", { name: "Actions for Digest" }));
  await screen.findByRole("menuitem", { name: /Run once/ });
  return user;
}

it("offers no Run once and no Resume while the page of a task is gone", async () => {
  const user = await openMenuOf({ ...task("PAUSED"), page: GONE_PAGE });

  const runOnce = screen.getByRole("menuitem", { name: /Run once/ });
  const resume = screen.getByRole("menuitem", { name: /Resume/ });
  expect(runOnce).toHaveAttribute("aria-disabled", "true");
  expect(resume).toHaveAttribute("aria-disabled", "true");
  await user.click(runOnce);
  await user.click(resume);
  expect(runScheduledTaskNow).not.toHaveBeenCalled();
  expect(updateScheduledTask).not.toHaveBeenCalled();
  // The owner can still edit the task, to choose another page.
  expect(screen.getByRole("menuitem", { name: /Edit/ })).not.toHaveAttribute(
    "aria-disabled",
    "true"
  );
});

it("still pauses an active task whose page is gone", async () => {
  jest
    .mocked(updateScheduledTask)
    .mockResolvedValue({ ...task("PAUSED"), page: GONE_PAGE });
  const user = await openMenuOf({ ...task("ACTIVE"), page: GONE_PAGE });

  expect(screen.getByRole("menuitem", { name: /Run once/ })).toHaveAttribute(
    "aria-disabled",
    "true"
  );
  await user.click(screen.getByRole("menuitem", { name: /Pause/ }));
  await waitFor(() =>
    expect(updateScheduledTask).toHaveBeenCalledWith("task", {
      status: "PAUSED",
    })
  );
});

it("offers Run once and Resume for a paused task whose page is there", async () => {
  await openMenuOf({
    ...task("PAUSED"),
    page: { artifact_id: "page", name: "Report", available: true },
  });

  for (const name of [/Run once/, /Resume/])
    expect(screen.getByRole("menuitem", { name })).not.toHaveAttribute(
      "aria-disabled",
      "true"
    );
});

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

it("opens a copy of a completed task in the new-task form", async () => {
  const user = await openMenu("COMPLETED");

  await user.click(screen.getByRole("menuitem", { name: /Duplicate/ }));

  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/app/automations/new?duplicate=task"
    )
  );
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

function runOnceToast() {
  const success = jest.mocked(toast.success).mock.calls.at(-1);
  expect(success?.[0]).toBe('Started a run of "Digest".');
  const action = success?.[1]?.action;
  expect(action?.label).toBe("View run");
  return action!;
}

it("links the Run once toast to the chat of the run", async () => {
  jest.spyOn(toast, "success");
  window.history.replaceState(null, "", "/app/automations");
  jest
    .mocked(runScheduledTaskNow)
    .mockResolvedValue({ run_id: "run-1", status: "QUEUED" });
  jest.mocked(listScheduledTaskRuns).mockResolvedValue({
    items: [
      {
        id: "run-1",
        chat_session_id: "chat-1",
      } as Awaited<ReturnType<typeof listScheduledTaskRuns>>["items"][number],
    ],
    next_cursor: null,
  });
  const user = await openMenu("PAUSED");

  await user.click(screen.getByRole("menuitem", { name: /Run once/ }));
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
  runOnceToast().onClick();

  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/app?chatId=chat-1&scheduledTask=task"
    )
  );
});

it("links the Run once toast to the run history while the run has no chat", async () => {
  jest.spyOn(toast, "success");
  window.history.replaceState(null, "", "/app/automations");
  jest
    .mocked(runScheduledTaskNow)
    .mockResolvedValue({ run_id: "run-1", status: "QUEUED" });
  jest.mocked(listScheduledTaskRuns).mockResolvedValue({
    items: [
      {
        id: "run-1",
        chat_session_id: null,
      } as Awaited<ReturnType<typeof listScheduledTaskRuns>>["items"][number],
    ],
    next_cursor: null,
  });
  const user = await openMenu("ACTIVE");

  await user.click(screen.getByRole("menuitem", { name: /Run once/ }));
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
  runOnceToast().onClick();

  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/automations/task")
  );
});

function BlockingGuard({ onBlock }: { onBlock: () => void }) {
  const { registerGuard } = useUnsavedChangesNavigation();
  useEffect(() => registerGuard(onBlock), [registerGuard, onBlock]);
  return null;
}

it("asks the unsaved changes guard before View run leaves the page", async () => {
  jest.spyOn(toast, "success");
  window.history.replaceState(null, "", "/app/automations/task/edit");
  jest
    .mocked(runScheduledTaskNow)
    .mockResolvedValue({ run_id: "run-1", status: "QUEUED" });
  jest.mocked(listScheduledTaskRuns).mockResolvedValue({
    items: [
      {
        id: "run-1",
        chat_session_id: "chat-1",
      } as Awaited<ReturnType<typeof listScheduledTaskRuns>>["items"][number],
    ],
    next_cursor: null,
  });
  const onBlock = jest.fn();
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(
    <UnsavedChangesNavigationProvider>
      <BlockingGuard onBlock={onBlock} />
      <ScheduledTaskMenu task={{ ...task("ACTIVE"), unviewed_run_count: 0 }} />
    </UnsavedChangesNavigationProvider>
  );
  await user.click(screen.getByRole("button", { name: "Actions for Digest" }));
  await user.click(await screen.findByRole("menuitem", { name: /Run once/ }));
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
  runOnceToast().onClick();

  await waitFor(() => expect(onBlock).toHaveBeenCalled());
  expect(window.location.pathname).toBe("/app/automations/task/edit");
});

it("says that a run is already in progress when Run once gets a 409", async () => {
  const warning = jest.spyOn(toast, "warning");
  jest
    .mocked(runScheduledTaskNow)
    .mockRejectedValue(
      new FetchError(
        "A run of this automation is already in progress",
        409,
        null
      )
    );
  const user = await openMenu("ACTIVE");

  await user.click(screen.getByRole("menuitem", { name: /Run once/ }));

  await waitFor(() =>
    expect(warning).toHaveBeenCalledWith("A run is already in progress", {
      description:
        '"Digest" already has a run in progress. Wait for it to end, then run it again.',
    })
  );
});

it.each([502, 503, 504])(
  "says that the run is not confirmed when a gateway answers %i",
  async (status) => {
    const warning = jest.spyOn(toast, "warning");
    const error = jest.spyOn(toast, "error");
    jest
      .mocked(runScheduledTaskNow)
      .mockRejectedValue(new FetchError("Gateway Timeout", status, null));
    const user = await openMenu("ACTIVE");

    await user.click(screen.getByRole("menuitem", { name: /Run once/ }));

    await waitFor(() =>
      expect(warning).toHaveBeenCalledWith(
        "Run not confirmed",
        expect.anything()
      )
    );
    expect(error).not.toHaveBeenCalled();
  }
);

it("says that the run is not confirmed when Run once gets no answer", async () => {
  const warning = jest.spyOn(toast, "warning");
  const error = jest.spyOn(toast, "error");
  jest
    .mocked(runScheduledTaskNow)
    .mockRejectedValue(new TypeError("Failed to fetch"));
  const user = await openMenu("ACTIVE");

  await user.click(screen.getByRole("menuitem", { name: /Run once/ }));

  await waitFor(() =>
    expect(warning).toHaveBeenCalledWith("Run not confirmed", {
      description:
        'Onyx could not confirm that the run of "Digest" started. Check the run history before you run it again.',
    })
  );
  expect(error).not.toHaveBeenCalled();
});
