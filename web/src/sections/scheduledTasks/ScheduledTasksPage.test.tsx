import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { handedOffChatPrompt } from "@/lib/chat/promptHandoff";
import ScheduledTasksPage from "@/sections/scheduledTasks/ScheduledTasksPage";
import { useNowMinute } from "@opal/hooks";
import { useScheduledTasks } from "@/lib/scheduledTasks/hooks";
import type { ScheduledTaskListItem } from "@/lib/scheduledTasks/types";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
}));
jest.mock("@opal/hooks", () => ({
  ...jest.requireActual("@opal/hooks"),
  useNowMinute: jest.fn(() => Date.now()),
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
    prompt: `Prompt of ${name}`,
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

it("lists the user's tasks, then the suggestions of one category", () => {
  render(<ScheduledTasksPage />);

  const mine = screen.getByRole("region", { name: "Your Automations" });
  expect(mine).toHaveTextContent("Digest");
  expect(mine).toHaveTextContent("Recap");
  expect(mine).toHaveTextContent("Paused");
  const suggested = screen.getByRole("region", {
    name: "Suggested Automations",
  });
  expect(
    within(suggested).getByRole("button", { name: "Daily Briefings" })
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(suggested).getByRole("button", { name: "Engineering" })
  ).toHaveAttribute("aria-pressed", "false");
  expect(suggested).toHaveTextContent("Morning Briefing");
  expect(suggested).not.toHaveTextContent("Pull Request Review Queue");
  expect(suggested).not.toHaveTextContent("Industry News");
});

it("shows the suggestions of the category pill that the user picks", async () => {
  const user = setupUser();
  render(<ScheduledTasksPage />);

  await user.click(screen.getByRole("button", { name: "Engineering" }));

  const suggested = screen.getByRole("region", {
    name: "Suggested Automations",
  });
  expect(
    within(suggested).getByRole("button", { name: "Engineering" })
  ).toHaveAttribute("aria-pressed", "true");
  expect(suggested).toHaveTextContent("Pull Request Review Queue");
  expect(suggested).not.toHaveTextContent("Morning Briefing");

  await user.click(
    screen.getByRole("button", { name: "Research and Reporting" })
  );
  expect(suggested).toHaveTextContent("Industry News");
  expect(suggested).not.toHaveTextContent("Pull Request Review Queue");
});

it("searches the suggestions of every category", async () => {
  const user = setupUser();
  render(<ScheduledTasksPage />);

  await user.type(screen.getByRole("searchbox"), "news");

  expect(
    screen.queryByRole("region", { name: "Your Automations" })
  ).not.toBeInTheDocument();
  const suggested = screen.getByRole("region", {
    name: "Suggested Automations",
  });
  // Industry News is under Research and Reporting, not the selected pill.
  expect(suggested).toHaveTextContent("Industry News");
  expect(suggested).not.toHaveTextContent("Morning Briefing");
  expect(
    within(suggested).queryByRole("button", { name: "Daily Briefings" })
  ).not.toBeInTheDocument();
});

it("finds a suggestion by the name of its integration", async () => {
  const user = setupUser();
  render(<ScheduledTasksPage />);

  await user.type(screen.getByRole("searchbox"), "hubspot");

  const suggested = screen.getByRole("region", {
    name: "Suggested Automations",
  });
  expect(suggested).toHaveTextContent("Deal Pipeline Review");
  expect(suggested).not.toHaveTextContent("Pull Request Review Queue");
});

it("moves to the suggestions of the picked category with the arrow keys", async () => {
  jest.mocked(useScheduledTasks).mockReturnValue({
    data: { items: [] },
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  } as unknown as ReturnType<typeof useScheduledTasks>);
  const user = setupUser();
  render(<ScheduledTasksPage />);

  await user.click(screen.getByRole("button", { name: "Engineering" }));
  await user.click(screen.getByRole("searchbox"));
  await user.keyboard("{ArrowDown}");

  expect(
    screen.getByTestId("scheduled-task-template-prReviewQueue")
  ).toHaveFocus();
});

it("creates from scratch or with the chat from the New Automation menu", async () => {
  const user = setupUser();
  render(<ScheduledTasksPage />);

  await user.click(screen.getByRole("button", { name: "New Automation" }));
  await user.click(
    await screen.findByRole("menuitem", { name: /Start from scratch/ })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/automations/new")
  );

  await user.click(screen.getByRole("button", { name: "New Automation" }));
  await user.click(
    await screen.findByRole("menuitem", { name: /Build with Onyx/ })
  );
  await waitFor(() => expect(window.location.pathname).toBe("/app"));
  const params = new URLSearchParams(window.location.search);
  expect(params.has("user-prompt")).toBe(false);
  expect(params.has("send-on-load")).toBe(false);
  expect(handedOffChatPrompt(params.get("prompt-handoff"))).toBe(
    "Create an automation that "
  );
});

function cronTask(name: string, cron: string, words: string) {
  return {
    ...task(name, "PAUSED"),
    human_readable_schedule: words,
    editor_mode: "advanced" as const,
    editor_state: { mode: "advanced" as const, payload: { cron } },
  };
}

it("shows a cron schedule in words, not as cron", () => {
  jest.mocked(useScheduledTasks).mockReturnValue({
    data: {
      items: [
        cronTask("Weekdays", "0 9 * * 1-5", "server words for weekdays"),
        cronTask("Quarter hours", "*/15 9-17 * * *", "Every 15 minutes, 9-5"),
      ],
    },
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  } as unknown as ReturnType<typeof useScheduledTasks>);
  render(<ScheduledTasksPage />);

  const mine = screen.getByRole("region", { name: "Your Automations" });
  // A cron at one time on some weekdays uses the translated wording.
  expect(mine).toHaveTextContent(/Mon, Tue, Wed, Thu, and Fri at 9:00\sAM/);
  // Another cron uses the server's description.
  expect(mine).toHaveTextContent("Every 15 minutes, 9-5");
  expect(mine).not.toHaveTextContent("0 9 * * 1-5");
  expect(mine).not.toHaveTextContent("server words for weekdays");
});

it("shows how the last run went, with the new-results dot only in the sidebar", () => {
  const failed: ScheduledTaskListItem = {
    ...task("Digest", "ACTIVE"),
    last_run: {
      id: "run-1",
      status: "FAILED",
      trigger_source: "SCHEDULED",
      started_at: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
      finished_at: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
      chat_session_id: null,
      earlier_owner_chat: false,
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
  expect(
    screen.queryByRole("img", { name: "New results" })
  ).not.toBeInTheDocument();
});

it("shows a run in progress on the task row", () => {
  const startedAt = new Date(Date.now() - 60 * 1000).toISOString();
  jest.mocked(useScheduledTasks).mockReturnValue({
    data: {
      items: [
        {
          ...task("Digest", "ACTIVE"),
          last_run: {
            id: "run-1",
            status: "QUEUED",
            trigger_source: "MANUAL_RUN_NOW",
            started_at: startedAt,
            finished_at: null,
            chat_session_id: null,
            summary: null,
            skip_reason: null,
            error_class: null,
            revision: 1,
            viewed_revision: null,
          },
        },
      ],
    },
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  } as unknown as ReturnType<typeof useScheduledTasks>);
  render(<ScheduledTasksPage />);

  const mine = screen.getByRole("region", { name: "Your Automations" });
  expect(mine).toHaveTextContent("Queued · 1m ago");
});

it("shows a stopped early and a dropped last run as the run history does", () => {
  const ended = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
  function withLastRun(
    name: string,
    status: "SUCCEEDED" | "FAILED",
    errorClass: string
  ): ScheduledTaskListItem {
    return {
      ...task(name, "ACTIVE"),
      last_run: {
        id: `run-${name}`,
        status,
        trigger_source: "SCHEDULED",
        started_at: ended,
        finished_at: ended,
        chat_session_id: null,
        earlier_owner_chat: false,
        summary: null,
        skip_reason: null,
        error_class: errorClass,
        revision: 1,
        viewed_revision: null,
      },
    };
  }
  jest.mocked(useScheduledTasks).mockReturnValue({
    data: {
      items: [
        withLastRun("Digest", "SUCCEEDED", "step_limit"),
        withLastRun("Recap", "FAILED", "no_worker"),
      ],
    },
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  } as unknown as ReturnType<typeof useScheduledTasks>);

  render(<ScheduledTasksPage />);

  const mine = screen.getByRole("region", { name: "Your Automations" });
  expect(mine).toHaveTextContent("Stopped early · 2h ago");
  expect(mine).toHaveTextContent("Dropped · 2h ago");
  expect(mine).not.toHaveTextContent(/Succeeded|Failed/);
});

it("never shows a run that ended in this minute as in the future", () => {
  const finishedAt = Date.now();
  jest.mocked(useNowMinute).mockReturnValue(finishedAt - 45 * 1000);
  jest.mocked(useScheduledTasks).mockReturnValue({
    data: {
      items: [
        {
          ...task("Digest", "ACTIVE"),
          last_run: {
            id: "run-1",
            status: "SUCCEEDED",
            trigger_source: "SCHEDULED",
            started_at: new Date(finishedAt - 60 * 1000).toISOString(),
            finished_at: new Date(finishedAt).toISOString(),
            chat_session_id: null,
            summary: null,
            skip_reason: null,
            error_class: null,
            revision: 1,
            viewed_revision: null,
          },
        },
      ],
    },
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  } as unknown as ReturnType<typeof useScheduledTasks>);

  render(<ScheduledTasksPage />);

  const mine = screen.getByRole("region", { name: "Your Automations" });
  expect(mine).toHaveTextContent("Succeeded · now");
  jest.mocked(useNowMinute).mockImplementation(() => Date.now());
});
