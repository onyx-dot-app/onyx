import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { handedOffChatPrompt } from "@/lib/chat/promptHandoff";
import { draftKey } from "@/hooks/useDraft";
import ScheduledTaskEditor from "@/sections/scheduledTasks/ScheduledTaskEditor";
import { FetchError } from "@/lib/fetcher";
import {
  createScheduledTask,
  previewSchedule,
  runScheduledTaskNow,
  updateScheduledTask,
} from "@/lib/scheduledTasks/svc";
import { duplicateScheduledTaskHref } from "@/lib/scheduledTasks/paths";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import { mutate } from "swr";
import type { TaskIntegrationLink } from "@/lib/scheduledTasks/taskTypes";

// A fixed browser zone that is not UTC, so a test on a UTC machine sees a
// value that only the browser zone can give.
const mockBrowserZone = "America/New_York";
const OTHER_ZONE = "Asia/Tokyo";

function savedTask(fields: Partial<ScheduledTaskDetail>): ScheduledTaskDetail {
  return {
    id: "task",
    name: "Digest",
    prompt: "Summarize",
    rrule: "DTSTART:20260101T000000\nRRULE:FREQ=HOURLY",
    timezone: mockBrowserZone,
    cron_expression: null,
    editor_mode: "interval",
    editor_state: { mode: "interval", payload: { unit: "hours", every: 1 } },
    persona_id: null,
    model_configuration_id: null,
    model_name: null,
    status: "ACTIVE",
    next_run_at: null,
    next_runs: [],
    pending_dispatch_at: null,
    last_run: null,
    integrations: [],
    integration_problems: [],
    human_readable_schedule: "Every hour at minute 0",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...fields,
  };
}

let mockUserResolution = "resolved";
jest.mock("@/providers/UserProvider", () => ({
  useUser: () =>
    mockUserResolution === "resolved"
      ? { user: { id: "user-1", tenant_id: null }, userResolution: "resolved" }
      : { user: null, userResolution: mockUserResolution },
}));

// The task that the editor loads; undefined for a new task.
let mockTask: ScheduledTaskDetail | undefined;
let mockValidating = false;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ replace: jest.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@/lib/scheduledTasks/svc", () => ({
  createScheduledTask: jest.fn(),
  runScheduledTaskNow: jest.fn(),
  updateScheduledTask: jest.fn(),
  // No answer unless a test gives one.
  previewSchedule: jest.fn(() => new Promise(() => {})),
}));
jest.mock("@/lib/scheduledTasks/hooks", () => ({
  ...jest.requireActual("@/lib/scheduledTasks/hooks"),
  revalidateScheduledRunViews: jest.fn().mockResolvedValue(undefined),
  useBrowserTimeZone: () => mockBrowserZone,
}));
jest.mock("swr", () => ({
  ...jest.requireActual("swr"),
  __esModule: true,
  default: (
    key: string | [string, string] | null,
    _fetcher: unknown,
    config?: { onSuccess?: (data: ScheduledTaskDetail) => void }
  ) => {
    const { useEffect } = jest.requireActual<typeof import("react")>("react");
    const task = key ? mockTask : undefined;
    // A fetch that ends calls onSuccess; a cached value alone does not.
    const fetched = task && !mockValidating ? task : undefined;
    useEffect(() => {
      if (fetched) config?.onSuccess?.(fetched);
    }, [fetched]);
    return { data: task, error: undefined, isLoading: false };
  },
  mutate: jest.fn().mockResolvedValue(undefined),
}));
jest.mock("@/sections/scheduledTasks/ScheduleEditor", () => ({
  __esModule: true,
  default: function MockScheduleEditor({
    payload,
    onChange,
    timeZone,
    savedRuns,
    error,
    preview,
    minIntervalMinutes,
  }: {
    payload: unknown;
    onChange: (mode: string, payload: unknown) => void;
    timeZone: string;
    savedRuns?: string[];
    error?: string | null;
    preview?: { error: string | null } | null;
    minIntervalMinutes?: number;
  }) {
    return (
      <>
        <output data-testid="schedule-editor-error">
          {error || preview?.error}
        </output>
        <output data-testid="schedule-editor-minimum">
          {minIntervalMinutes}
        </output>
        <output data-testid="schedule-saved-runs">
          {JSON.stringify(savedRuns ?? null)}
        </output>
        <output data-testid="schedule-payload">
          {JSON.stringify(payload)}
        </output>
        <output data-testid="schedule-editor-time-zone">{timeZone}</output>
        <button
          onClick={() => onChange("interval", { unit: "minutes", every: 15 })}
        >
          every 15 minutes
        </button>
      </>
    );
  },
}));
jest.mock("@/sections/scheduledTasks/TaskAgentModelFields", () => ({
  __esModule: true,
  default: function MockAgentModel({
    personaId,
    modelConfigurationId,
    savedModel,
    onChange,
  }: {
    personaId: number | null;
    modelConfigurationId: number | null;
    savedModel: { id: number; name: string } | null;
    onChange: (next: {
      personaId: number | null;
      modelConfigurationId: number | null;
    }) => void;
  }) {
    return (
      <>
        <output data-testid="agent-model">
          {JSON.stringify([personaId, modelConfigurationId])}
        </output>
        <output data-testid="saved-model">{JSON.stringify(savedModel)}</output>
        <button
          onClick={() => onChange({ personaId: 4, modelConfigurationId: 7 })}
        >
          pick agent 4 and model 7
        </button>
      </>
    );
  },
}));
const mockPolicyUrls: string[] = [];
let mockRedirect: ((integrationId: number) => boolean | void) | undefined;
jest.mock("@/sections/scheduledTasks/TaskActionPolicies", () => ({
  __esModule: true,
  default: function MockPolicies({
    onChange,
    onEdit,
    onRedirect,
    url,
    restored,
  }: {
    onChange: (value: unknown[]) => void;
    onEdit?: () => void;
    onRedirect?: (integrationId: number) => boolean | void;
    url: string;
    restored?: { links: unknown[] | null } | null;
  }) {
    const { useEffect } = jest.requireActual("react");
    mockPolicyUrls.push(url);
    mockRedirect = onRedirect;
    const links = restored?.links ?? [];
    useEffect(() => onChange(links), [onChange]);
    const link = { integration_id: 3, tool_policies: {} };
    return (
      <>
        <button onClick={() => onRedirect?.(9)}>sign in in this tab</button>
        <button onClick={() => onChange([link])}>background sync</button>
        <button
          onClick={() => {
            onEdit?.();
            onChange([]);
          }}
        >
          turn off integration
        </button>
      </>
    );
  },
}));

beforeEach(() => {
  mockTask = undefined;
  mockValidating = false;
  jest.mocked(createScheduledTask).mockReset();
  jest.mocked(updateScheduledTask).mockReset();
  jest.mocked(runScheduledTaskNow).mockReset();
  window.history.replaceState(null, "", "/app/automations/new");
});

it("creates a task in the browser time zone and runs it", async () => {
  const user = setupUser();
  jest.mocked(createScheduledTask).mockResolvedValue(savedTask({}));
  render(<ScheduledTaskEditor />);

  await user.type(screen.getByTestId("scheduled-task-name"), " Digest ");
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");
  await user.click(screen.getByTestId("save-and-run-scheduled-task"));

  await waitFor(() =>
    expect(createScheduledTask).toHaveBeenCalledWith({
      name: "Digest",
      prompt: "Summarize",
      editor_mode: "daily_weekly",
      editor_payload: { time_of_day: "09:00", weekdays: [1, 2, 3, 4, 5] },
      timezone: mockBrowserZone,
      integrations: [],
      persona_id: null,
      model_configuration_id: null,
      run_immediately: true,
    })
  );
  // The schedule editor names the zone; no separate line repeats it.
  expect(screen.getByTestId("schedule-editor-time-zone")).toHaveTextContent(
    mockBrowserZone
  );
  expect(screen.queryByTestId("schedule-time-zone")).not.toBeInTheDocument();
  expect(mockPolicyUrls).toContain("/api/scheduled-tasks/action-policies");
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/automations/task")
  );
});

it("shows the reason for a refused save in the form until the next edit", async () => {
  const user = setupUser();
  const reason =
    "An automation can run at most one time every 15 minutes. Choose a schedule with at least 15 minutes between runs.";
  jest.mocked(createScheduledTask).mockRejectedValue(new Error(reason));
  render(<ScheduledTaskEditor />);

  await user.type(screen.getByTestId("scheduled-task-name"), "Digest");
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");
  await user.click(screen.getByTestId("save-scheduled-task"));

  expect(await screen.findByRole("alert")).toHaveTextContent(reason);
  expect(
    screen.getByText("Could not save the automation.")
  ).toBeInTheDocument();
  expect(screen.getByTestId("scheduled-task-form")).not.toHaveAttribute(
    "inert"
  );

  // A background update of the integrations is not an edit.
  await user.click(screen.getByText("background sync"));
  expect(screen.getByRole("alert")).toHaveTextContent(reason);
  await user.click(screen.getByText("turn off integration"));
  expect(screen.queryByText(reason)).not.toBeInTheDocument();

  await user.click(screen.getByTestId("save-scheduled-task"));
  expect(await screen.findByRole("alert")).toHaveTextContent(reason);
  await user.type(screen.getByTestId("scheduled-task-name"), "s");
  expect(screen.queryByText(reason)).not.toBeInTheDocument();

  // Undoing the edit does not bring back the old error.
  await user.type(screen.getByTestId("scheduled-task-name"), "{Backspace}");
  expect(screen.queryByText(reason)).not.toBeInTheDocument();

  await user.click(screen.getByTestId("save-scheduled-task"));
  expect(await screen.findByRole("alert")).toHaveTextContent(reason);
  await user.click(
    screen.getByRole("button", { name: "pick agent 4 and model 7" })
  );
  expect(screen.queryByText(reason)).not.toBeInTheDocument();
});

it("says when a name is too long and does not save", async () => {
  const user = setupUser();
  render(<ScheduledTaskEditor />);

  const name = screen.getByTestId("scheduled-task-name");
  await user.click(name);
  await user.paste("x".repeat(201));
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");

  expect(screen.getByText("Use 200 characters or fewer.")).toBeInTheDocument();
  expect(screen.getByTestId("save-scheduled-task")).toBeDisabled();
});

it("counts an emoji in a name as one character, as the server does", async () => {
  const user = setupUser();
  render(<ScheduledTaskEditor />);

  await user.click(screen.getByTestId("scheduled-task-name"));
  await user.paste("😀".repeat(200));
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");

  expect(
    screen.queryByText("Use 200 characters or fewer.")
  ).not.toBeInTheDocument();
});

it("locks the form while a save is pending", async () => {
  const user = setupUser();
  jest.mocked(createScheduledTask).mockReturnValue(new Promise(() => {}));
  render(<ScheduledTaskEditor />);

  expect(screen.getByTestId("scheduled-task-form")).not.toHaveAttribute(
    "inert"
  );
  await user.type(screen.getByTestId("scheduled-task-name"), "Digest");
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");
  await user.click(screen.getByTestId("save-scheduled-task"));

  expect(screen.getByTestId("scheduled-task-form")).toHaveAttribute("inert");
  expect(
    screen.getByTestId("schedule-payload").closest("[inert]")
  ).not.toBeNull();
});

it("sends no schedule when the user only renames a task", async () => {
  const user = setupUser();
  mockTask = savedTask({ timezone: OTHER_ZONE });
  jest.mocked(updateScheduledTask).mockResolvedValue(mockTask);
  render(<ScheduledTaskEditor taskId="task" />);

  expect(screen.queryByTestId("schedule-time-zone")).not.toBeInTheDocument();
  await user.clear(screen.getByTestId("scheduled-task-name"));
  await user.type(screen.getByTestId("scheduled-task-name"), "Renamed");
  await user.click(screen.getByTestId("save-scheduled-task"));

  await waitFor(() =>
    expect(updateScheduledTask).toHaveBeenCalledWith("task", {
      name: "Renamed",
      prompt: "Summarize",
      integrations: [],
    })
  );
});

it("saves an edited task, then runs it", async () => {
  const user = setupUser();
  const success = jest.spyOn(toast, "success");
  mockTask = savedTask({});
  jest.mocked(updateScheduledTask).mockResolvedValue(mockTask);
  jest
    .mocked(runScheduledTaskNow)
    .mockResolvedValue({ run_id: "run-1", status: "QUEUED" });
  render(<ScheduledTaskEditor taskId="task" />);

  await user.click(screen.getByTestId("save-and-run-scheduled-task"));

  await waitFor(() => expect(runScheduledTaskNow).toHaveBeenCalledWith("task"));
  expect(
    jest.mocked(updateScheduledTask).mock.invocationCallOrder[0]
  ).toBeLessThan(jest.mocked(runScheduledTaskNow).mock.invocationCallOrder[0]!);
  expect(success).toHaveBeenCalledWith(
    "Automation updated. A run started.",
    expect.objectContaining({
      action: expect.objectContaining({ label: "View run" }),
    })
  );
});

it("keeps the edit and says so when a run is already in progress", async () => {
  const user = setupUser();
  const warning = jest.spyOn(toast, "warning");
  mockTask = savedTask({});
  jest.mocked(updateScheduledTask).mockResolvedValue(mockTask);
  jest
    .mocked(runScheduledTaskNow)
    .mockRejectedValue(new FetchError("in progress", 409, null));
  render(<ScheduledTaskEditor taskId="task" />);

  await user.click(screen.getByTestId("save-and-run-scheduled-task"));

  await waitFor(() =>
    expect(warning).toHaveBeenCalledWith("Automation updated.", {
      description: "A run is already in progress, so no new run started.",
    })
  );
  expect(updateScheduledTask).toHaveBeenCalled();
});

it("sends the agent and the model of a task only when the user changes them", async () => {
  const user = setupUser();
  mockTask = savedTask({
    persona_id: 2,
    model_configuration_id: 3,
    model_name: "Claude Opus",
  });
  jest.mocked(updateScheduledTask).mockResolvedValue(mockTask);
  render(<ScheduledTaskEditor taskId="task" />);

  expect(screen.getByTestId("agent-model")).toHaveTextContent("[2,3]");
  // The select shows the saved model before the model list loads it.
  expect(screen.getByTestId("saved-model")).toHaveTextContent(
    JSON.stringify({ id: 3, name: "Claude Opus" })
  );
  await user.click(
    screen.getByRole("button", { name: "pick agent 4 and model 7" })
  );
  await user.click(screen.getByTestId("save-scheduled-task"));

  await waitFor(() =>
    expect(updateScheduledTask).toHaveBeenCalledWith("task", {
      name: "Digest",
      prompt: "Summarize",
      integrations: [],
      persona_id: 4,
      model_configuration_id: 7,
    })
  );
});

it("gives the schedule editor the task's zone, then the browser's after a change", async () => {
  const user = setupUser();
  mockTask = savedTask({ timezone: OTHER_ZONE });
  render(<ScheduledTaskEditor taskId="task" />);

  expect(screen.getByTestId("schedule-editor-time-zone")).toHaveTextContent(
    OTHER_ZONE
  );
  await user.click(screen.getByRole("button", { name: "every 15 minutes" }));
  expect(screen.getByTestId("schedule-editor-time-zone")).toHaveTextContent(
    mockBrowserZone
  );
});

it("moves a task to the browser time zone when the user changes its schedule", async () => {
  const user = setupUser();
  mockTask = savedTask({ timezone: OTHER_ZONE });
  jest.mocked(updateScheduledTask).mockResolvedValue(mockTask);
  render(<ScheduledTaskEditor taskId="task" />);

  await user.click(screen.getByRole("button", { name: "every 15 minutes" }));
  expect(screen.getByTestId("schedule-time-zone")).toHaveTextContent(
    `This automation runs in ${OTHER_ZONE}. A save changes it to your time zone, ${mockBrowserZone}.`
  );
  await user.click(screen.getByTestId("save-scheduled-task"));

  await waitFor(() =>
    expect(updateScheduledTask).toHaveBeenCalledWith("task", {
      name: "Digest",
      prompt: "Summarize",
      integrations: [],
      editor_mode: "interval",
      editor_payload: { unit: "minutes", every: 15 },
      timezone: mockBrowserZone,
    })
  );
});

it("shows a rule that the editor cannot show and keeps it on save", async () => {
  const user = setupUser();
  mockTask = savedTask({
    editor_mode: "advanced",
    editor_state: null,
    rrule: "DTSTART:20260105T090000\nRRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=TU",
    timezone: OTHER_ZONE,
    human_readable_schedule: "Every 2 weeks on Tuesday at 9:00 AM",
    next_runs: ["2026-01-06T00:00:00Z"],
  });
  jest.mocked(updateScheduledTask).mockResolvedValue(mockTask);
  render(<ScheduledTaskEditor taskId="task" />);

  expect(screen.queryByTestId("schedule-payload")).not.toBeInTheDocument();
  expect(screen.getByTestId("read-only-schedule")).toHaveTextContent(
    "Every 2 weeks on Tuesday at 9:00 AM"
  );
  expect(
    screen.getByText("The editor cannot show this schedule. A save keeps it.")
  ).toBeInTheDocument();
  // The next runs use the time zone of the task, not the browser's.
  expect(
    screen.getByText(/^Next runs in Asia\/Tokyo: Jan 6, 2026, 9:00\sAM$/)
  ).toBeInTheDocument();
  expect(screen.getByTestId("schedule-time-zone")).toHaveTextContent(
    `Time zone: ${OTHER_ZONE}`
  );
  await user.clear(screen.getByTestId("scheduled-task-name"));
  await user.type(screen.getByTestId("scheduled-task-name"), "Biweekly");
  await user.click(screen.getByTestId("save-scheduled-task"));

  await waitFor(() =>
    expect(updateScheduledTask).toHaveBeenCalledWith("task", {
      name: "Biweekly",
      prompt: "Summarize",
      integrations: [],
    })
  );
});

it("shows the schedule of a completed task in the user's language", () => {
  mockTask = savedTask({
    status: "COMPLETED",
    editor_mode: "interval",
    editor_state: {
      mode: "interval",
      payload: { unit: "minutes", every: 15 },
    },
    rrule:
      "DTSTART:20260105T090000\nRRULE:FREQ=MINUTELY;INTERVAL=15;UNTIL=20260105T100000Z",
    human_readable_schedule: "Server description",
  });
  render(<ScheduledTaskEditor taskId="task" />);

  expect(screen.getByTestId("read-only-schedule")).toHaveTextContent(
    "Every 15 minutes"
  );
});

it("shows the schedule of a completed task without an editor", async () => {
  const user = setupUser();
  mockTask = savedTask({
    status: "COMPLETED",
    rrule: "DTSTART:20260105T090000\nRRULE:FREQ=DAILY;UNTIL=20260105T090000",
    human_readable_schedule: "Once on Jan 5, 2026 at 9:00 AM",
  });
  jest.mocked(updateScheduledTask).mockResolvedValue(mockTask);
  render(<ScheduledTaskEditor taskId="task" />);

  expect(screen.queryByTestId("schedule-payload")).not.toBeInTheDocument();
  expect(
    screen.getByText(
      "This automation is completed. Its schedule has no more runs."
    )
  ).toBeInTheDocument();
  await user.clear(screen.getByTestId("scheduled-task-name"));
  await user.type(screen.getByTestId("scheduled-task-name"), "Reminder");
  await user.click(screen.getByTestId("save-scheduled-task"));

  await waitFor(() =>
    expect(updateScheduledTask).toHaveBeenCalledWith("task", {
      name: "Reminder",
      prompt: "Summarize",
      integrations: [],
    })
  );
});

const DRAFT_KEY = draftKey("scheduledTask", ":user-1:new");
const DRAFT = {
  name: "",
  prompt: "",
  mode: "interval",
  payload: { unit: "minutes", every: 15 },
  choice: { personaId: null, modelConfigurationId: null },
  integrations: { links: [], connectingId: 9 },
};

function leaveIsBlocked() {
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  return unload.defaultPrevented;
}

it("restores the form that a sign-in redirect saved, once", () => {
  sessionStorage.setItem(
    DRAFT_KEY,
    JSON.stringify({ ...DRAFT, name: "Kept name", prompt: "Kept prompt" })
  );
  render(<ScheduledTaskEditor />);

  expect(screen.getByTestId("scheduled-task-name")).toHaveValue("Kept name");
  expect(screen.getByTestId("scheduled-task-prompt")).toHaveValue(
    "Kept prompt"
  );
  expect(screen.getByTestId("schedule-payload")).toHaveTextContent(
    JSON.stringify(DRAFT.payload)
  );
  expect(sessionStorage.getItem(DRAFT_KEY)).toBeNull();
});

it("restores the sign-in draft once the user loads after the return", () => {
  sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ ...DRAFT, name: "Kept" }));
  mockUserResolution = "loading";
  const { rerender } = render(<ScheduledTaskEditor />);
  expect(screen.queryByTestId("scheduled-task-name")).not.toBeInTheDocument();

  mockUserResolution = "resolved";
  rerender(<ScheduledTaskEditor />);
  expect(screen.getByTestId("scheduled-task-name")).toHaveValue("Kept");
});

it("keeps the sign-in draft while the user cannot be loaded", () => {
  sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ ...DRAFT, name: "Kept" }));
  mockUserResolution = "unavailable";
  const { rerender } = render(<ScheduledTaskEditor />);
  expect(
    screen.getByText(
      "Could not load your account. Reload the page to try again."
    )
  ).toBeInTheDocument();
  expect(screen.queryByTestId("scheduled-task-name")).not.toBeInTheDocument();

  mockUserResolution = "resolved";
  rerender(<ScheduledTaskEditor />);
  expect(screen.getByTestId("scheduled-task-name")).toHaveValue("Kept");
});

it("refuses a late sign-in redirect after a save started or the form closed", async () => {
  const user = setupUser();
  jest.mocked(createScheduledTask).mockReturnValue(new Promise(() => {}));
  const { unmount } = render(<ScheduledTaskEditor />);
  await user.type(screen.getByTestId("scheduled-task-name"), "Digest");
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");
  await user.click(screen.getByTestId("save-scheduled-task"));

  expect(mockRedirect?.(9)).toBe(false);
  const redirect = mockRedirect;
  unmount();
  expect(redirect?.(9)).toBe(false);
  expect(sessionStorage.getItem(DRAFT_KEY)).toBeNull();
});

it("saves the form before a sign-in leaves the page, without a leave warning", async () => {
  const user = setupUser();
  render(<ScheduledTaskEditor />);
  await user.type(screen.getByTestId("scheduled-task-name"), "Digest");
  await user.click(screen.getByRole("button", { name: "every 15 minutes" }));
  await user.click(screen.getByRole("button", { name: "sign in in this tab" }));

  expect(JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? "")).toEqual({
    ...DRAFT,
    name: "Digest",
  });
  expect(leaveIsBlocked()).toBe(false);
  sessionStorage.clear();
});

it("warns before leaving a restored draft even when only its integrations changed", () => {
  sessionStorage.setItem(
    DRAFT_KEY,
    JSON.stringify({ ...DRAFT, payload: { unit: "hours", every: 1 } })
  );
  render(<ScheduledTaskEditor />);
  expect(leaveIsBlocked()).toBe(true);
});

function chatPrompt(): string | null {
  expect(window.location.search).not.toContain("user-prompt");
  return handedOffChatPrompt(
    new URLSearchParams(window.location.search).get("prompt-handoff")
  );
}

it("opens a chat that creates the automation", async () => {
  const user = setupUser();
  render(<ScheduledTaskEditor />);

  await user.click(screen.getByRole("button", { name: "Build with Onyx" }));

  await waitFor(() => expect(window.location.pathname).toBe("/app"));
  expect(chatPrompt()).toBe("Create an automation that ");
});

it("keeps the typed prompt on the form when the storage refuses the handoff", async () => {
  const user = setupUser();
  const showError = jest.spyOn(toast, "error");
  render(<ScheduledTaskEditor />);
  const before = window.location.href;
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Secret plan");
  const setItem = jest
    .spyOn(Storage.prototype, "setItem")
    .mockImplementation(() => {
      throw new Error("blocked");
    });
  try {
    await user.click(screen.getByRole("button", { name: "Build with Onyx" }));
  } finally {
    setItem.mockRestore();
  }

  expect(showError).toHaveBeenCalledWith("Could not open the chat. Try again.");
  expect(window.location.href).toBe(before);
  expect(window.location.href).not.toContain("Secret");
  expect(screen.getByTestId("scheduled-task-prompt")).toHaveValue(
    "Secret plan"
  );
  showError.mockRestore();
});

it("takes the typed prompt to the chat without a leave warning", async () => {
  const user = setupUser();
  render(<ScheduledTaskEditor />);

  await user.type(screen.getByTestId("scheduled-task-prompt"), " Summarize ");
  await user.click(screen.getByRole("button", { name: "Build with Onyx" }));

  await waitFor(() => expect(window.location.pathname).toBe("/app"));
  expect(chatPrompt()).toBe(
    "Create an automation that runs this prompt:\n\nSummarize"
  );
});

it("warns before the chat entry drops edits other than the prompt", async () => {
  const user = setupUser();
  render(<ScheduledTaskEditor />);

  await user.type(screen.getByTestId("scheduled-task-name"), "Digest");
  await user.click(screen.getByRole("button", { name: "Build with Onyx" }));

  expect(
    await screen.findByText("Discard unsaved changes?")
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/app/automations/new");
});

it("offers no chat entry when it edits a task", async () => {
  mockTask = savedTask({});
  render(<ScheduledTaskEditor taskId="task" />);

  await screen.findByTestId("scheduled-task-form");
  expect(
    screen.queryByRole("button", { name: "Build with Onyx" })
  ).not.toBeInTheDocument();
});

it("keeps a long prompt out of the chat URL", async () => {
  const user = setupUser();
  const long = "Summarize the incidents. ".repeat(400);
  render(<ScheduledTaskEditor />);

  await user.click(screen.getByTestId("scheduled-task-prompt"));
  await user.paste(long);
  await user.click(screen.getByRole("button", { name: "Build with Onyx" }));

  await waitFor(() => expect(window.location.pathname).toBe("/app"));
  expect(window.location.search.length).toBeLessThan(100);
  expect(chatPrompt()).toBe(
    `Create an automation that runs this prompt:\n\n${long.trim()}`
  );
});

it("shows the fetched runs of the loaded rule, and words for a rule saved elsewhere", () => {
  mockTask = savedTask({ next_runs: ["2099-01-01T10:00:00Z"] });
  const { rerender } = render(<ScheduledTaskEditor taskId="task" />);

  mockTask = savedTask({ next_runs: ["2099-01-01T11:00:00Z"] });
  rerender(<ScheduledTaskEditor taskId="task" />);
  expect(screen.getByTestId("schedule-saved-runs")).toHaveTextContent(
    '["2099-01-01T11:00:00Z"]'
  );

  mockTask = savedTask({
    rrule: "DTSTART:20260101T000000\nRRULE:FREQ=DAILY",
    timezone: OTHER_ZONE,
    next_runs: ["2099-01-02T00:00:00Z"],
  });
  rerender(<ScheduledTaskEditor taskId="task" />);
  expect(screen.getByTestId("schedule-saved-runs")).toHaveTextContent("null");
  expect(screen.getByTestId("schedule-editor-time-zone")).toHaveTextContent(
    mockBrowserZone
  );
});

it("fetches the task again when the server's pending run starts", async () => {
  mockTask = savedTask({
    next_runs: ["2026-01-01T10:00:00Z"],
    pending_dispatch_at: new Date(Date.now() - 1000).toISOString(),
  });
  render(<ScheduledTaskEditor taskId="task" />);

  await waitFor(() =>
    expect(mutate).toHaveBeenCalledWith("/api/scheduled-tasks/task")
  );
});

const LINKS: TaskIntegrationLink[] = [
  {
    integration_id: 4,
    action_settings: { default: "allow", actions: { "7": "blocked" } },
  },
];

it("copies a task into a new task with its name, prompt, schedule, integrations, agent and model", async () => {
  const user = setupUser();
  mockTask = savedTask({
    id: "source",
    name: "Digest",
    prompt: "Summarize the week",
    timezone: OTHER_ZONE,
    editor_mode: "daily_weekly",
    editor_state: {
      mode: "daily_weekly",
      payload: { time_of_day: "08:00", weekdays: [1, 3] },
    },
    integrations: LINKS,
    persona_id: 2,
    model_configuration_id: 5,
    model_name: "Claude Opus",
  });
  jest.mocked(createScheduledTask).mockResolvedValue(savedTask({}));
  window.history.replaceState(null, "", duplicateScheduledTaskHref("source"));
  render(<ScheduledTaskEditor />);

  expect(screen.getByTestId("scheduled-task-name")).toHaveValue(
    "Copy of Digest"
  );
  // A copy is a new task: the form saves with a create, not an update.
  expect(screen.getByTestId("save-and-run-scheduled-task")).toBeInTheDocument();
  expect(mockPolicyUrls.at(-1)).toBe("/api/scheduled-tasks/action-policies");
  expect(leaveIsBlocked()).toBe(false);
  expect(screen.getByTestId("agent-model")).toHaveTextContent("[2,5]");
  expect(screen.getByTestId("saved-model")).toHaveTextContent(
    JSON.stringify({ id: 5, name: "Claude Opus" })
  );
  await user.click(screen.getByTestId("save-scheduled-task"));

  await waitFor(() =>
    expect(createScheduledTask).toHaveBeenCalledWith({
      name: "Copy of Digest",
      prompt: "Summarize the week",
      editor_mode: "daily_weekly",
      editor_payload: { time_of_day: "08:00", weekdays: [1, 3] },
      timezone: mockBrowserZone,
      integrations: LINKS,
      persona_id: 2,
      model_configuration_id: 5,
      run_immediately: false,
    })
  );
  expect(updateScheduledTask).not.toHaveBeenCalled();
});

it("copies the fresh source, not a cached one, and keeps it when the source changes again", () => {
  mockTask = savedTask({ name: "Cached" });
  mockValidating = true;
  window.history.replaceState(null, "", duplicateScheduledTaskHref("task"));
  const { rerender } = render(<ScheduledTaskEditor />);
  expect(screen.queryByTestId("scheduled-task-name")).not.toBeInTheDocument();

  mockTask = savedTask({ name: "Fresh" });
  mockValidating = false;
  rerender(<ScheduledTaskEditor />);
  expect(screen.getByTestId("scheduled-task-name")).toHaveValue(
    "Copy of Fresh"
  );

  mockTask = savedTask({ name: "Later" });
  rerender(<ScheduledTaskEditor />);
  expect(screen.getByTestId("scheduled-task-name")).toHaveValue(
    "Copy of Fresh"
  );
});

it("copies a rule that the editor cannot show as its cron form", () => {
  mockTask = savedTask({
    editor_state: null,
    cron_expression: "0 9 * * 1",
  });
  window.history.replaceState(null, "", duplicateScheduledTaskHref("task"));
  render(<ScheduledTaskEditor />);

  expect(screen.getByTestId("schedule-payload")).toHaveTextContent(
    JSON.stringify({ cron: "0 9 * * 1" })
  );
});

it("copies a cron longer than a create accepts as the default schedule", () => {
  mockTask = savedTask({
    editor_state: { mode: "advanced", payload: { cron: "1 ".repeat(200) } },
  });
  window.history.replaceState(null, "", duplicateScheduledTaskHref("task"));
  render(<ScheduledTaskEditor />);

  expect(screen.getByTestId("schedule-payload")).not.toHaveTextContent("1 1 1");
});

it("keeps the name of a copy within the limit", () => {
  mockTask = savedTask({ name: "x".repeat(200) });
  window.history.replaceState(null, "", duplicateScheduledTaskHref("task"));
  render(<ScheduledTaskEditor />);

  expect(screen.getByTestId("scheduled-task-name")).toHaveValue(
    `Copy of ${"x".repeat(192)}`
  );
});

it("points out the placeholders of a suggestion and saves without a confirmation", async () => {
  const user = setupUser();
  jest.mocked(createScheduledTask).mockResolvedValue(savedTask({}));
  window.history.replaceState(
    null,
    "",
    "/app/automations/new?template=competitorWatch"
  );
  render(<ScheduledTaskEditor />);

  expect(screen.getByTestId("scheduled-task-placeholders")).toHaveTextContent(
    "Replace [competitor names] with your own words."
  );
  await user.click(screen.getByTestId("save-and-run-scheduled-task"));
  await waitFor(() =>
    expect(createScheduledTask).toHaveBeenCalledWith(
      expect.objectContaining({ run_immediately: true })
    )
  );
});

it("drops the placeholder hint when no placeholder is left", async () => {
  const user = setupUser();
  jest.mocked(createScheduledTask).mockResolvedValue(savedTask({}));
  window.history.replaceState(
    null,
    "",
    "/app/automations/new?template=researchDigest"
  );
  render(<ScheduledTaskEditor />);

  const prompt = screen.getByTestId("scheduled-task-prompt");
  await user.clear(prompt);
  await user.click(prompt);
  await user.paste("Find papers about robotics, see [the list](https://x.y)");
  expect(
    screen.queryByTestId("scheduled-task-placeholders")
  ).not.toBeInTheDocument();
});

function preview(fields: { error?: string | null; min?: number }) {
  return {
    human_readable_schedule: null,
    next_runs: [],
    error: fields.error ?? null,
    min_interval_minutes: fields.min ?? 60,
  };
}

it("does not save a schedule that the server check refuses", async () => {
  const user = setupUser();
  const reason = "The day of week field '8' is not valid. Use 0-7 or SUN-SAT.";
  jest
    .mocked(previewSchedule)
    .mockResolvedValueOnce(preview({ error: reason }));
  render(<ScheduledTaskEditor />);
  await waitFor(() =>
    expect(screen.getByTestId("schedule-editor-error")).toHaveTextContent(
      reason
    )
  );

  await user.type(screen.getByTestId("scheduled-task-name"), "Digest");
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");

  expect(screen.getByTestId("save-scheduled-task")).toBeDisabled();
  expect(screen.getByTestId("save-and-run-scheduled-task")).toBeDisabled();
});

it("refuses an interval under the server's minimum before a check", async () => {
  const user = setupUser();
  jest.mocked(previewSchedule).mockResolvedValueOnce(preview({ min: 60 }));
  render(<ScheduledTaskEditor />);
  await waitFor(() =>
    expect(screen.getByTestId("schedule-editor-minimum")).toHaveTextContent(
      "60"
    )
  );
  await user.type(screen.getByTestId("scheduled-task-name"), "Digest");
  await user.type(screen.getByTestId("scheduled-task-prompt"), "Summarize");

  await user.click(screen.getByText("every 15 minutes"));

  expect(screen.getByTestId("schedule-editor-error")).toHaveTextContent(
    "Choose an interval of at least 1 hour."
  );
  expect(screen.getByTestId("save-scheduled-task")).toBeDisabled();
});

it("refuses a save of an unchanged schedule saved before the minimum", async () => {
  const reason =
    "An automation can run at most one time every 60 minutes. Choose a schedule with at least 60 minutes between runs.";
  mockTask = savedTask({
    rrule: "DTSTART:20260101T000000\nRRULE:FREQ=MINUTELY;INTERVAL=15",
    editor_state: {
      mode: "interval",
      payload: { unit: "minutes", every: 15 },
    },
  });
  jest
    .mocked(previewSchedule)
    .mockResolvedValueOnce(preview({ error: reason }));
  render(<ScheduledTaskEditor taskId="task" />);

  // The check gives the minimum, so the form then names it itself.
  await waitFor(() =>
    expect(screen.getByTestId("schedule-editor-error")).toHaveTextContent(
      "Choose an interval of at least 1 hour."
    )
  );
  expect(screen.getByTestId("save-scheduled-task")).toBeDisabled();
});

it("saves a rename of a task whose saved cron is over the create limit", async () => {
  const user = setupUser();
  const cron = `${"0,".repeat(130)}0 9 * * *`;
  expect(cron.length).toBeGreaterThan(256);
  mockTask = savedTask({
    editor_mode: "advanced",
    editor_state: { mode: "advanced", payload: { cron } },
  });
  jest.mocked(updateScheduledTask).mockResolvedValue(savedTask({}));
  render(<ScheduledTaskEditor taskId="task" />);

  await user.type(screen.getByTestId("scheduled-task-name"), "s");
  await user.click(screen.getByTestId("save-scheduled-task"));

  expect(previewSchedule).not.toHaveBeenCalled();
  expect(updateScheduledTask).toHaveBeenCalledWith(
    "task",
    expect.not.objectContaining({ editor_payload: expect.anything() })
  );
});
