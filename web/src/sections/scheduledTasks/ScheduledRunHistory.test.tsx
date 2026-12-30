import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import ScheduledRunHistory from "@/sections/scheduledTasks/ScheduledRunHistory";
import {
  listScheduledTaskRuns,
  markScheduledRunsViewed,
} from "@/lib/scheduledTasks/svc";
import type {
  ScheduledRunListResponse,
  ScheduledRunSummary,
} from "@/lib/scheduledTasks/types";

const mockReplace = jest.fn();
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ replace: mockReplace }),
}));
jest.mock("@/lib/scheduledTasks/svc", () => ({
  listScheduledTaskRuns: jest.fn(),
  markScheduledRunsViewed: jest.fn(),
}));
jest.mock("@/lib/scheduledTasks/hooks", () => ({
  ...jest.requireActual("@/lib/scheduledTasks/hooks"),
  revalidateScheduledRunViews: jest.fn().mockResolvedValue(undefined),
}));

// The runs the fake server holds, newest first. A page ends with a cursor
// when more runs follow it.
let serverRuns: ScheduledRunSummary[] = [];
let pageSize = 50;

function serve(url: string): ScheduledRunListResponse {
  const query = new URL(url, "http://localhost").searchParams;
  if (query.get("unviewed") === "true") return { items: [], next_cursor: null };
  const cursor = query.get("cursor");
  const start = cursor
    ? serverRuns.findIndex((candidate) => candidate.id === cursor) + 1
    : 0;
  const items = serverRuns.slice(start, start + pageSize);
  const last = items[items.length - 1];
  return {
    items,
    next_cursor: last && start + pageSize < serverRuns.length ? last.id : null,
  };
}

beforeAll(() => {
  global.fetch = jest.fn(async (input: RequestInfo | URL) => {
    const body = serve(String(input));
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
});

function run(
  id: string,
  overrides: Partial<ScheduledRunSummary> = {}
): ScheduledRunSummary {
  return {
    id,
    status: "SUCCEEDED",
    trigger_source: "SCHEDULED",
    started_at: "2026-10-30T10:00:00Z",
    finished_at: "2026-10-30T10:01:00Z",
    chat_session_id: `chat-${id}`,
    summary: null,
    skip_reason: null,
    error_class: null,
    error_detail: null,
    revision: 1,
    viewed_revision: 1,
    ...overrides,
  };
}

beforeEach(() => {
  pageSize = 50;
  window.history.replaceState(null, "", "/app/automations/task");
  mockReplace.mockReset();
  jest.mocked(listScheduledTaskRuns).mockReset();
  jest.mocked(markScheduledRunsViewed).mockReset();
});

it("opens a run's chat and leaves a run without a chat closed", async () => {
  const user = setupUser();
  serverRuns = [
    run("chat", { status: "CANCELLED", error_class: "approval_timeout" }),
    run("closed", { chat_session_id: null }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(await screen.findByText("Cancelled")).toBeInTheDocument();
  expect(
    screen.getByText(
      "Cancelled: nobody answered the approval within 24 hours. To skip approval, set the action to Allow in Approval settings. If Allow is not available, answer the next approval within 24 hours."
    )
  ).toBeInTheDocument();

  const rows = screen.getAllByRole("row").slice(1);
  // A run without a chat is not a click target: no focus, no hover.
  expect(rows[0]).toHaveAttribute("tabindex", "0");
  expect(rows[1]).not.toHaveAttribute("tabindex");
  expect(rows[1]).toHaveAttribute("data-passive");
  await user.click(rows[1]!);
  expect(markScheduledRunsViewed).not.toHaveBeenCalled();
  expect(mockReplace).not.toHaveBeenCalled();

  await user.click(rows[0]!);
  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/app?chatId=chat-chat&scheduledTask=task"
    )
  );
});

const RETIRED =
  "This run is no longer available. Runs from before automations moved to chat cannot be opened.";
const NO_CHAT =
  "This run has no chat to open. It ended before its chat started, or it is from before automations moved to chat.";
const DELETED = "This run's chat was deleted, so there is no chat to open.";
const RETIRED_DETAIL =
  "This run is from before automations moved to chat, so it cannot open.";

it.each([
  [
    "retired with a summary",
    "SUCCEEDED",
    null,
    "Old result",
    "Old result",
    RETIRED,
  ],
  ["retired", "SUCCEEDED", null, null, RETIRED_DETAIL, RETIRED],
  ["failed", "FAILED", null, "Old result", "Old result", NO_CHAT],
  ["deleted", "CANCELLED", "chat_deleted", "Old result", "Old result", DELETED],
] as const)(
  "explains why a %s run with no chat cannot open",
  async (_name, status, errorClass, summary, detail, reason) => {
    const user = setupUser();
    serverRuns = [
      run("closed", {
        status,
        chat_session_id: null,
        error_class: errorClass,
        summary,
      }),
    ];
    render(<ScheduledRunHistory taskId="task" />);

    expect(await screen.findByText(detail)).toBeInTheDocument();

    await waitFor(() =>
      expect(document.querySelector("[data-run-closed]")).not.toBeNull()
    );
    await user.hover(document.querySelector("[data-run-closed]")!);
    expect((await screen.findAllByText(reason)).length).toBeGreaterThan(0);
  }
);

it("shows why a run cannot open on a tap and over its cells", async () => {
  const user = setupUser();
  serverRuns = [run("closed", { status: "SUCCEEDED", chat_session_id: null })];
  render(<ScheduledRunHistory taskId="task" />);

  await screen.findByText(RETIRED_DETAIL);
  const detail = document.querySelector<HTMLElement>("[data-run-closed]")!;
  await user.hover(detail);
  expect((await screen.findAllByText(RETIRED)).length).toBeGreaterThan(0);
  await user.unhover(detail);
  await waitFor(() => expect(screen.queryAllByText(RETIRED)).toHaveLength(0));

  await user.pointer({ keys: "[TouchA]", target: detail });
  expect((await screen.findAllByText(RETIRED)).length).toBeGreaterThan(0);
  await user.pointer({ keys: "[TouchA]", target: document.body });
  await waitFor(() => expect(screen.queryAllByText(RETIRED)).toHaveLength(0));
});

it("marks every unviewed run viewed", async () => {
  const user = setupUser();
  const unviewed = run("new", { revision: 2, viewed_revision: 1 });
  serverRuns = [unviewed, run("seen")];
  jest
    .mocked(listScheduledTaskRuns)
    .mockResolvedValue({ items: [unviewed], next_cursor: null });
  jest
    .mocked(markScheduledRunsViewed)
    .mockResolvedValue({ items: [], next_cursor: null });
  render(<ScheduledRunHistory taskId="task" />);

  expect(
    await screen.findAllByRole("img", { name: "New results" })
  ).toHaveLength(1);
  await user.click(screen.getByRole("button", { name: "Mark all viewed" }));

  await waitFor(() =>
    expect(markScheduledRunsViewed).toHaveBeenCalledWith("task", [unviewed])
  );
  expect(listScheduledTaskRuns).toHaveBeenCalledWith("task", {
    limit: 100,
    unviewed: true,
  });
});

it("keeps updating a run that a new run pushes off the first page", async () => {
  const user = setupUser();
  pageSize = 2;
  const at = (hour: number) =>
    `2026-10-30T${String(hour).padStart(2, "0")}:00:00Z`;
  const pushed = run("one", {
    started_at: at(1),
    status: "RUNNING",
    summary: "first run",
  });
  serverRuns = [
    // Unviewed, so Mark all viewed can refresh the history.
    run("two", {
      started_at: at(2),
      summary: "second run",
      revision: 1,
      viewed_revision: null,
    }),
    pushed,
    run("zero", { started_at: at(0), summary: "oldest run" }),
  ];
  jest
    .mocked(listScheduledTaskRuns)
    .mockResolvedValue({ items: [], next_cursor: null });
  render(<ScheduledRunHistory taskId="task" />);
  await screen.findByText("first run");
  await user.click(screen.getByRole("button", { name: "Load more" }));
  await screen.findByText("oldest run");

  // A new run arrives, and the run it pushes off the first page finishes.
  serverRuns = [
    run("three", {
      started_at: at(3),
      summary: "newest run",
      revision: 1,
      viewed_revision: null,
    }),
    run("two", { started_at: at(2), summary: "second run" }),
    { ...pushed, status: "SUCCEEDED", summary: "first run done" },
    run("zero", { started_at: at(0), summary: "oldest run" }),
  ];
  await user.click(screen.getByRole("button", { name: "Mark all viewed" }));

  await waitFor(() =>
    expect(
      screen.getAllByText(/run( done)?$/).map((cell) => cell.textContent)
    ).toEqual(["newest run", "second run", "first run done", "oldest run"])
  );
});

it("names why a run failed on, skipped for or waited for an integration", async () => {
  serverRuns = [
    run("needs", {
      status: "FAILED",
      error_class: "needs_integration",
      error_detail: "Slack",
    }),
    run("waited", {
      status: "CANCELLED",
      error_class: "integration_wait_timeout",
    }),
    run("waiting", {
      status: "SKIPPED",
      chat_session_id: null,
      skip_reason: "needs_sign_in",
    }),
    run("busy", {
      status: "SKIPPED",
      chat_session_id: null,
      skip_reason: "prior_in_flight",
    }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(
    await screen.findByText(
      "Failed: connect Slack in the run chat to finish this run."
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Cancelled: an integration did not work for 7 days, so the automation was paused. Fix the integration in Customize, then resume the automation."
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Skipped: an earlier run was waiting for an integration sign-in."
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Skipped: the previous run was still running. To make up this run, use Run once after the previous run ends."
    )
  ).toBeInTheDocument();
});

it("shows which runs updated the automation's page, and why a run did not", async () => {
  serverRuns = [
    run("updated", { published_page_version: 3, summary: "Refreshed." }),
    // A run that wrote the page's saved data and published no version.
    run("saved", { page_data_revision: 1798582370161616, summary: "Saved." }),
    run("unchanged", { status: "FAILED", error_class: "page_not_updated" }),
    run("no-chat", {
      status: "FAILED",
      error_class: "page_not_updated",
      chat_session_id: null,
    }),
    run("gone", {
      status: "CANCELLED",
      error_class: "page_gone",
      chat_session_id: null,
    }),
    // A run from before the automation named a page.
    run("earlier", { summary: "Done." }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(await screen.findAllByText("Artifact updated")).toHaveLength(2);
  expect(screen.getAllByText("Succeeded")).toHaveLength(1);
  expect(
    screen.getByText(
      "Failed: the run ended without updating the artifact. Open the chat to see why."
    )
  ).toBeVisible();
  expect(
    screen.getByText(
      "Failed: the run ended without updating the artifact. Use Run once to try again."
    )
  ).toBeVisible();
  expect(
    screen.getByText(
      "Cancelled: the artifact of this automation is gone. Edit the automation to choose another artifact or no artifact, then resume it."
    )
  ).toBeVisible();
});

it("marks a run that used all its steps as stopped early, not succeeded", async () => {
  serverRuns = [
    run("limit", {
      error_class: "step_limit",
      summary: "Found two of the three reports.",
    }),
    run("bare", { error_class: "step_limit" }),
    run("done", { summary: "All three reports." }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(await screen.findAllByText("Stopped early")).toHaveLength(2);
  expect(screen.getAllByText("Succeeded")).toHaveLength(1);
  expect(
    screen.getByText("Found two of the three reports.")
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Stopped early: the run used all its steps before it finished."
    )
  ).toBeInTheDocument();
});

it("marks a run that no worker ran as dropped, with its reason", async () => {
  serverRuns = [
    run("queued", { status: "FAILED", error_class: "no_worker" }),
    run("stopped", { status: "FAILED", error_class: "worker_stopped" }),
    run("broken", { status: "FAILED", error_class: "timeout" }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(await screen.findAllByText("Dropped")).toHaveLength(2);
  expect(screen.getAllByText("Failed")).toHaveLength(1);
  expect(
    screen.getByText(
      "Dropped: no worker started this run. Ask your admin to check the automation workers."
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "Dropped: the run got no response in 15 minutes. Use Run once to try again."
    )
  ).toBeInTheDocument();
});

it("shows the full reason of a dropped run with no chat on a tap", async () => {
  const user = setupUser();
  const reason =
    "Dropped: no worker started this run. Ask your admin to check the automation workers.";
  serverRuns = [
    run("queued", {
      status: "FAILED",
      error_class: "no_worker",
      chat_session_id: null,
    }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  const detail = await screen.findByText(reason);
  await user.pointer({ keys: "[TouchA]", target: detail });
  expect((await screen.findAllByText(reason)).length).toBeGreaterThan(1);
  expect(screen.queryByText(NO_CHAT)).not.toBeInTheDocument();
});

it("lets the keyboard reach the reason of a dropped run with no chat", async () => {
  const user = setupUser();
  const reason =
    "Dropped: the run got no response in 15 minutes. Use Run once to try again.";
  serverRuns = [
    run("stopped", {
      status: "FAILED",
      error_class: "worker_stopped",
      chat_session_id: null,
    }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  await screen.findByText(reason);
  await user.tab();
  while (
    document.activeElement !== document.body &&
    !document.activeElement?.closest("[data-run-closed]")
  ) {
    await user.tab();
  }
  expect(document.activeElement?.closest("[data-run-closed]")).not.toBeNull();
  expect((await screen.findAllByText(reason)).length).toBeGreaterThan(1);
});

it("lets the keyboard reach the next step of a failed run with no chat", async () => {
  const user = setupUser();
  const text =
    "Failed: you can no longer chat. Ask an admin for chat access, then resume the automation if it is paused.";
  serverRuns = [
    run("paused", {
      status: "FAILED",
      error_class: "owner_cannot_chat",
      chat_session_id: null,
    }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  await screen.findByText(text);
  await user.tab();
  while (
    document.activeElement !== document.body &&
    !document.activeElement?.closest("[data-run-closed]")
  ) {
    await user.tab();
  }
  expect(document.activeElement?.closest("[data-run-closed]")).not.toBeNull();
  expect((await screen.findAllByText(text)).length).toBeGreaterThan(1);
});

it.each([
  [
    "stuck",
    true,
    "Dropped: a worker problem stopped this run. Use Run once to try again.",
  ],
  [
    "timeout",
    true,
    "Failed: the run reached the time limit of a chat turn. Split the prompt into smaller automations.",
  ],
  [
    "owner_cannot_chat",
    false,
    "Failed: you can no longer chat. Ask an admin for chat access, then resume the automation if it is paused.",
  ],
  [
    "rate_limited",
    false,
    "Failed: the usage limit was reached. Use Run once after the limit resets.",
  ],
  [
    "agent_exception",
    true,
    "Failed: the run hit an error. Open the chat to see what happened, or use Run once to try again.",
  ],
  [
    "agent_exception",
    false,
    "Failed: the run hit an error. Use Run once to try again.",
  ],
  [
    "needs_integration",
    true,
    "Failed: an integration needs sign-in. Open the chat to connect it.",
  ],
  [
    "a_future_code",
    true,
    "The run did not finish. Open the chat to see what happened.",
  ],
  [
    "a_future_code",
    false,
    "The run did not finish. Use Run once to try again.",
  ],
] as const)(
  "explains a %s failure (chat: %s) with a next step and no raw code",
  async (errorClass, hasChat, text) => {
    serverRuns = [
      run("failed", {
        status: "FAILED",
        error_class: errorClass,
        chat_session_id: hasChat ? "chat-failed" : null,
      }),
    ];
    render(<ScheduledRunHistory taskId="task" />);

    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(errorClass))).toBeNull();
  }
);

it("gives the next step after the detail of a run error", async () => {
  serverRuns = [
    run("detail", {
      status: "FAILED",
      error_class: "agent_exception",
      error_detail: "The model is not available.",
    }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(
    await screen.findByText(
      "Failed: The model is not available. Open the chat to see what happened, or use Run once to try again."
    )
  ).toBeInTheDocument();
});

it("explains a timed-out run with its next step, not the chat's own text", async () => {
  serverRuns = [
    run("limit", {
      status: "FAILED",
      error_class: "timeout",
      error_detail: "The chat turn reached its time limit.",
    }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(
    await screen.findByText(
      "Failed: the run reached the time limit of a chat turn. Split the prompt into smaller automations."
    )
  ).toBeInTheDocument();
});

it("labels a Run once run as Manual", async () => {
  serverRuns = [
    run("manual", { trigger_source: "MANUAL_RUN_NOW", summary: "done" }),
    run("timed", { summary: "done too" }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  expect(await screen.findByText("Manual")).toBeInTheDocument();
  expect(screen.getByText("Scheduled")).toBeInTheDocument();
});

it("shows the whole detail of a run without a chat over its detail cell", async () => {
  const user = setupUser();
  const text =
    "Failed: you can no longer chat. Ask an admin for chat access, then resume the automation if it is paused.";
  serverRuns = [
    run("paused", {
      status: "FAILED",
      error_class: "owner_cannot_chat",
      chat_session_id: null,
    }),
  ];
  render(<ScheduledRunHistory taskId="task" />);

  const detail = await screen.findByText(text);
  await user.hover(detail);
  expect((await screen.findAllByText(text)).length).toBeGreaterThan(1);
  expect(screen.queryByText(NO_CHAT)).toBeNull();
});
