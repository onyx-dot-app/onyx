import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import ToolApprovalCard from "@/lib/timeline/chat/message/messageComponents/ToolApprovalCard";
import { type ToolApproval, useToolRequestUi } from "@/lib/chat/toolApprovals";
import {
  PacketType,
  ToolApprovalRequest,
} from "@/app/app/services/streamingModels";
import type { ApprovalDecisionResponse } from "@/lib/chat/types";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { followChatStream } from "@/lib/chat/settleChatSession";
import {
  fetchSettledChatSession,
  readChatSessionStatus,
  waitForChatResponseEnd,
} from "@/lib/chat/sessionReadiness";
import { processRawChatHistory } from "@/app/app/services/lib";
import type { BackendChatSession, Message } from "@/app/app/types";
import type { ChatSessionStatus } from "@/lib/chat/types";
import type { ChatStream } from "@/app/app/types";
import messages from "@/i18n/messages/en.json";
import type { ScheduledTaskApproval } from "@/lib/scheduledTasks/approval";
import { SvgBlocks } from "@opal/icons";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";

jest.mock("@/lib/integrations/hooks", () => ({
  ...jest.requireActual("@/lib/integrations/hooks"),
  useMemberIntegrations: () => ({ data: [] }),
}));
jest.mock("@/lib/chat/settleChatSession", () => ({
  ...jest.requireActual("@/lib/chat/settleChatSession"),
  followChatStream: jest.fn(),
}));
jest.mock("@/lib/chat/sessionReadiness", () => ({
  fetchSettledChatSession: jest.fn(),
  readChatSessionStatus: jest.fn(),
  waitForChatResponseEnd: jest.fn(),
}));
jest.mock("@/app/app/services/lib", () => ({
  ...jest.requireActual("@/app/app/services/lib"),
  processRawChatHistory: jest.fn(),
}));

const continuation: ChatStream = { stream_id: 900, response_ids: [82] };

function status(processing: boolean): ChatSessionStatus {
  return {
    is_processing: processing,
    current_stream: processing ? continuation : null,
    has_active_subagents: false,
    has_startable_input: false,
    latest_response_id: 82,
    approvals_version: "2",
  };
}

const copy = messages.common.approvalCard;

/** The one-line record a decided request leaves. */
function record(status: keyof typeof copy.record): string {
  return copy.record[status].replace("{headline}", "Create issue");
}

const request: ToolApprovalRequest = {
  type: PacketType.TOOL_APPROVAL_REQUEST,
  approval_id: "approval-1",
  tool_call_id: "call-1",
  tool_name: "mcp__3__github__create_issue",
  display_name: "Create issue",
  arguments: { title: "Fix login", labels: ["bug", "p1"] },
  agent_name: null,
};
const approval: ToolApproval = { turnIndex: 1, status: "pending", request };

/** Status reads of the chat's status subscriber, as the chat queue mounts it. */
const statusReads = jest.fn(async () => status(false));

/** A waiting card as the trailing region renders it: a decision this client
 * made decides its status. */
function Harness({ agentName = null }: { agentName?: string | null }) {
  const status = useToolRequestUi((state) =>
    state.localStatuses.get(request.approval_id)
  );
  useSWR(SWR_KEYS.chatSessionStatus("session"), statusReads, {
    revalidateOnMount: false,
  });
  return (
    <ToolApprovalCard
      approval={{
        ...approval,
        request: { ...request, agent_name: agentName },
        status: status ?? "pending",
      }}
    />
  );
}

function respond(status: number, body: unknown) {
  return jest
    .spyOn(global, "fetch")
    .mockResolvedValue(new Response(JSON.stringify(body), { status }));
}

function decided(
  decision: ApprovalDecisionResponse["decision"],
  decidedVia: ApprovalDecisionResponse["decided_via"] = "USER",
  next: ChatStream | null = null
): ApprovalDecisionResponse {
  return {
    approval_id: "approval-1",
    decision,
    decided_via: decidedVia,
    continuation: next,
  };
}

async function clickApprove() {
  await setupUser().click(
    screen.getByRole("button", { name: copy.approveOnce.ariaLabel })
  );
}

beforeEach(() => {
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  statusReads.mockClear();
  useChatSessionStore.setState({
    sessions: new Map(),
    currentSessionId: "session",
  });
  jest.mocked(followChatStream).mockReset();
  jest.mocked(readChatSessionStatus).mockReset();
  jest.mocked(waitForChatResponseEnd).mockReset();
});
afterEach(() => jest.restoreAllMocks());

describe("Pending request", () => {
  it("names the tool and shows the arguments", () => {
    render(<Harness />);

    expect(
      screen.getByRole("button", {
        name: /^Approval requested: Create issue/,
      })
    ).toBeInTheDocument();
    expect(screen.getByText("Fix login")).toBeVisible();
    expect(screen.getByText("bug, p1")).toBeVisible();
  });
});

describe("Background agent request", () => {
  it("names the agent that wants to run the tool", () => {
    render(<Harness agentName="Researcher" />);

    expect(
      screen.getByText("Researcher wants to run Create issue")
    ).toBeVisible();
  });
});

describe("Continuation", () => {
  it.each([
    ["follows the stream the server names", continuation],
    ["follows nothing while the server names no stream", null],
  ] as const)("after a decision, %s", async (_, next) => {
    respond(200, decided("APPROVED", "USER", next));
    render(<Harness />);

    await clickApprove();

    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(record("approved"))
    );
    if (next)
      expect(followChatStream).toHaveBeenCalledWith(
        "session",
        next,
        expect.any(String)
      );
    else expect(followChatStream).not.toHaveBeenCalled();
    expect(readChatSessionStatus).not.toHaveBeenCalled();
  });

  it("in incognito, follows the next stream when the server names none", async () => {
    useChatSessionStore
      .getState()
      .createSession("session", { incognito: true, chatState: "input" });
    jest.mocked(waitForChatResponseEnd).mockResolvedValue(continuation);
    respond(200, decided("APPROVED", "USER", null));
    render(<Harness />);

    await clickApprove();

    await waitFor(() =>
      expect(followChatStream).toHaveBeenCalledWith(
        "session",
        continuation,
        expect.any(String)
      )
    );
    expect(waitForChatResponseEnd).toHaveBeenCalledWith("session");
    expect(statusReads).not.toHaveBeenCalled();
  });

  const asked = { placement: { turn_index: 1, tab_index: 0 }, obj: request };
  const answer = (packets: Message["packets"]): Message => ({
    nodeId: 2,
    messageId: 82,
    type: "assistant",
    message: "",
    files: [],
    packets,
    toolCall: null,
    parentNodeId: 1,
  });
  const savedPage = {
    messages: [],
    packets: [],
  } as unknown as BackendChatSession;

  it("in incognito, reads a continuation that already ended from the saved answer", async () => {
    const finalText = {
      placement: { turn_index: 2, tab_index: 0 },
      obj: { type: "message_delta" as const, content: "Created the issue." },
    };
    useChatSessionStore.getState().createSession("session", {
      incognito: true,
      chatState: "input",
      messageTree: new Map([[2, answer([asked])]]),
    });
    jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
    jest.mocked(fetchSettledChatSession).mockResolvedValue(savedPage);
    jest
      .mocked(processRawChatHistory)
      .mockReturnValue(
        new Map([
          [7, { ...answer([asked, finalText]), nodeId: 7, parentNodeId: 6 }],
        ])
      );
    respond(200, decided("APPROVED", "USER", null));
    render(<Harness />);

    await clickApprove();

    await waitFor(() =>
      expect(
        useChatSessionStore
          .getState()
          .sessions.get("session")
          ?.messageTree.get(2)
      ).toMatchObject({
        nodeId: 2,
        parentNodeId: 1,
        packets: [asked, finalText],
      })
    );
    expect(followChatStream).not.toHaveBeenCalled();
  });

  it("in incognito, drops a saved answer once a newer reader took the answer over", async () => {
    const continued = {
      placement: { turn_index: 2, tab_index: 0 },
      obj: { type: "message_delta" as const, content: "Continued" },
    };
    useChatSessionStore.getState().createSession("session", {
      incognito: true,
      chatState: "input",
      messageTree: new Map([[2, answer([asked])]]),
    });
    jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
    const page = Promise.withResolvers<BackendChatSession>();
    jest.mocked(fetchSettledChatSession).mockReturnValue(page.promise);
    jest
      .mocked(processRawChatHistory)
      .mockReturnValue(new Map([[2, answer([asked])]]));
    respond(200, decided("APPROVED", "USER", null));
    render(<Harness />);

    await clickApprove();
    await waitFor(() => expect(fetchSettledChatSession).toHaveBeenCalled());
    act(() => {
      const store = useChatSessionStore.getState();
      store.updateSessionData("session", {
        chatState: "streaming",
        readerFinished: new Promise<void>(() => {}),
        messageTree: new Map([[2, answer([asked, continued])]]),
      });
    });
    await act(async () => {
      page.resolve(savedPage);
      await page.promise;
    });

    expect(
      useChatSessionStore.getState().sessions.get("session")?.messageTree.get(2)
        ?.packets
    ).toEqual([asked, continued]);
  });

  it.each([
    ["reads the chat's status for the resumed agent", "Researcher", null],
    ["reads the chat's status for the root's later turn", null, null],
    ["follows the agent's named stream instead", "Researcher", continuation],
  ] as const)("after a decision, %s", async (_, agentName, next) => {
    respond(200, decided("APPROVED", "USER", next));
    render(<Harness agentName={agentName} />);

    await clickApprove();

    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(record("approved"))
    );
    await waitFor(() =>
      expect(statusReads).toHaveBeenCalledTimes(next === null ? 1 : 0)
    );
  });

  it.each([
    ["follows the running stream", true],
    ["follows nothing while the chat is idle", false],
  ] as const)(
    "after a refused decision, reads the status once and %s",
    async (_, processing) => {
      jest.mocked(readChatSessionStatus).mockResolvedValue(status(processing));
      respond(409, { detail: "already decided" });
      render(<Harness />);

      await clickApprove();

      await waitFor(() =>
        expect(screen.getByRole("status")).toHaveTextContent(record("closed"))
      );
      await waitFor(() =>
        expect(readChatSessionStatus).toHaveBeenCalledWith("session")
      );
      expect(readChatSessionStatus).toHaveBeenCalledTimes(1);
      // Lets the decision handler finish after the status read.
      await act(async () => {});
      if (processing)
        await waitFor(() =>
          expect(followChatStream).toHaveBeenCalledWith(
            "session",
            continuation,
            expect.any(String)
          )
        );
      else expect(followChatStream).not.toHaveBeenCalled();
    }
  );
});

test("an action that asks each time offers no approval for the chat", () => {
  render(
    <ToolApprovalCard
      approval={{
        ...approval,
        request: { ...request, can_approve_for_chat: false },
      }}
    />
  );
  expect(
    screen.queryByRole("button", { name: copy.approveChat.tooltip })
  ).not.toBeInTheDocument();
});

test("a plugin hook's reason for asking shows on the card", () => {
  render(
    <ToolApprovalCard
      approval={{
        ...approval,
        request: {
          ...request,
          can_approve_for_chat: false,
          reason: "Confirm the issue's labels.",
        },
      }}
    />
  );
  expect(screen.getByText("Confirm the issue's labels.")).toBeInTheDocument();
});

test("a plugin hook's reason shows without bidi controls", () => {
  render(
    <ToolApprovalCard
      approval={{
        ...approval,
        request: { ...request, reason: "Confirm\u202E the labels." },
      }}
    />
  );
  expect(screen.getByText("Confirm the labels.")).toBeInTheDocument();
});

describe("Decision outcomes", () => {
  it("posts the decision and shows the server's answer before the resolution arrives", async () => {
    const fetchMock = respond(200, decided("APPROVED", "SESSION_GRANT"));
    render(<Harness />);

    await setupUser().click(
      screen.getByRole("button", { name: copy.approveChat.tooltip })
    );

    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(
        record("approvedForChat")
      )
    );
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/chat/approvals/approval-1/decision",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ decision: "approve_session" }),
      })
    );
  });

  it("shows a disabled tool when the policy rejects the approval", async () => {
    respond(200, decided("REJECTED", "POLICY"));
    render(<Harness />);

    await clickApprove();

    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(record("disabled"))
    );
  });

  it.each([409, 404])(
    "closes the request without the raw detail for a %s response",
    async (code) => {
      jest.mocked(readChatSessionStatus).mockResolvedValue(status(false));
      respond(code, { detail: "raw backend detail" });
      render(<Harness />);

      await clickApprove();

      await waitFor(() =>
        expect(screen.getByRole("status")).toHaveTextContent(record("closed"))
      );
      expect(screen.queryByText("raw backend detail")).not.toBeInTheDocument();
    }
  );

  it("keeps the request actionable after another failure", async () => {
    jest.spyOn(console, "error").mockImplementation(() => {});
    respond(500, { detail: "raw backend detail" });
    render(<Harness />);

    await clickApprove();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      copy.submitError
    );
    expect(
      screen.getByRole("button", { name: copy.approveOnce.ariaLabel })
    ).toBeEnabled();
  });
});

describe("Blocked send", () => {
  function mockReducedMotion(reduce: boolean) {
    jest.spyOn(window, "matchMedia").mockImplementation(
      (query) =>
        ({
          matches: reduce && query === "(prefers-reduced-motion: reduce)",
          media: query,
        }) as MediaQueryList
    );
  }

  it.each([
    [false, "smooth"],
    [true, "auto"],
  ] as const)(
    "scrolls the nudged card into view and shakes it (reduced motion: %s)",
    async (reduce, behavior) => {
      mockReducedMotion(reduce);
      const scrollIntoView = jest.fn();
      Element.prototype.scrollIntoView = scrollIntoView;
      render(<ToolApprovalCard approval={approval} />);
      const card = screen.getByTestId("tool-approval-card");

      act(() => useToolRequestUi.getState().nudgeRequest("other-approval"));
      expect(scrollIntoView).not.toHaveBeenCalled();

      act(() => useToolRequestUi.getState().nudgeRequest("approval-1"));
      expect(scrollIntoView).toHaveBeenCalledWith({
        behavior,
        block: "center",
      });
      await waitFor(() =>
        expect(card).toHaveClass("motion-safe:animate-shake")
      );

      act(() => useToolRequestUi.getState().nudgeRequest("approval-1"));
      expect(card).not.toHaveClass("motion-safe:animate-shake");
      await waitFor(() =>
        expect(card).toHaveClass("motion-safe:animate-shake")
      );

      fireEvent.animationEnd(card);
      expect(card).not.toHaveClass("motion-safe:animate-shake");
    }
  );

  it("does not repeat a handled nudge when the card mounts again", () => {
    mockReducedMotion(false);
    const scrollIntoView = jest.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    const first = render(<ToolApprovalCard approval={approval} />);
    act(() => useToolRequestUi.getState().nudgeRequest("approval-1"));
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    first.unmount();

    render(<ToolApprovalCard approval={approval} />);

    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(useToolRequestUi.getState().nudge).toBeNull();
  });
});

describe("A command's app request", () => {
  const commandRequest: ToolApprovalRequest = {
    ...request,
    tool_name: "create_issue",
    arguments: {
      method: "POST",
      origin: "https://api.github.com",
      path: "/repos/acme/app/issues",
    },
    can_approve_for_chat: false,
    can_approve_for_command: true,
    app_name: "GitHub",
  };

  function CommandHarness() {
    const status = useToolRequestUi((state) =>
      state.localStatuses.get(request.approval_id)
    );
    return (
      <ToolApprovalCard
        approval={{
          ...approval,
          request: commandRequest,
          status: status ?? "pending",
        }}
      />
    );
  }

  it("offers approval for the command, not for the chat, and posts it", async () => {
    const fetchMock = respond(200, decided("APPROVED", "COMMAND_GRANT"));
    render(<CommandHarness />);

    expect(
      screen.getByRole("button", {
        name: /^Approval requested: Create issue in GitHub/,
      })
    ).toBeInTheDocument();
    expect(screen.getByText("/repos/acme/app/issues")).toBeVisible();
    expect(screen.getByText("https://api.github.com")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: copy.approveChat.tooltip })
    ).not.toBeInTheDocument();

    await setupUser().click(
      screen.getByRole("button", { name: copy.approveCommand.tooltip })
    );

    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(
        copy.record.approvedForCommand.replace(
          "{headline}",
          "Create issue in GitHub"
        )
      )
    );
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/chat/approvals/approval-1/decision",
      expect.objectContaining({
        body: JSON.stringify({ decision: "approve_command" }),
      })
    );
  });

  it("shows when the request expires", () => {
    render(
      <ToolApprovalCard
        approval={{
          ...approval,
          request: { ...commandRequest, expires_at: "2099-01-01T00:00:00Z" },
        }}
      />
    );

    expect(
      screen.getByRole("button", {
        name: /^Approval requested: Create issue in GitHub/,
      })
    ).toHaveTextContent(/Approve by \d{1,2}:\d{2}\s?[AP]M$/);
  });

  it("offers no wider approval for a request that asks each time", () => {
    render(
      <ToolApprovalCard
        approval={{
          ...approval,
          request: { ...commandRequest, can_approve_for_command: false },
        }}
      />
    );

    expect(
      screen.queryByRole("button", { name: copy.approveCommand.tooltip })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: copy.approveChat.tooltip })
    ).not.toBeInTheDocument();
  });
});

describe("A scheduled task's creation request", () => {
  const taskCopy = messages.scheduledTasks.approval;
  const zone = "America/New_York";
  const runs = ["2026-12-07T14:00:00Z"];
  const prompt = "Summarize the open escalations.\n\nGroup them by customer.";
  const task: ScheduledTaskApproval = {
    kind: "scheduled_task_create",
    name: "Escalations digest",
    prompt,
    schedule: "Every 2 hours",
    timezone: zone,
    next_runs: runs,
    integrations: [
      {
        id: 7,
        name: "Slack",
        app_type: "SLACK",
        needs_sign_in: false,
      },
      {
        id: 8,
        name: "Linear",
        app_type: "LINEAR",
        needs_sign_in: true,
      },
    ],
    skills: [
      {
        id: "skill-1",
        name: "weekly-report",
        description: "Writes the weekly report",
        source: "custom",
      },
    ],
  };
  const taskRequest: ToolApprovalRequest = {
    ...request,
    tool_name: "CronCreate",
    display_name: "Create scheduled task: Escalations digest",
    arguments: { ...task },
    can_approve_for_chat: false,
  };
  const header = /^Approval requested: Create scheduled task/;

  function renderTask(
    args: Record<string, unknown> = { ...task },
    toolName = "CronCreate"
  ) {
    return render(
      <ToolApprovalCard
        approval={{
          ...approval,
          request: { ...taskRequest, tool_name: toolName, arguments: args },
        }}
      />
    );
  }

  const taskId = "6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b";
  const resumeTask = {
    ...task,
    kind: "scheduled_task_resume",
    task_id: taskId,
  };

  it("shows the headline and the schedule at all times", () => {
    renderTask();

    expect(screen.getByRole("status")).toHaveTextContent(
      "Approval requested: Create scheduled task"
    );
    expect(screen.getByText("Every 2 hours · America/New_York")).toBeVisible();
    // The headline stays on one line; a cut one shows in a tooltip.
    expect(screen.getByText("Create scheduled task")).toHaveClass("truncate");
    expect(screen.getByText("Every 2 hours · America/New_York")).toHaveClass(
      "font-main-ui-muted"
    );
    expect(screen.queryByRole("button", { name: header })).toBeNull();
    expect(screen.getByText(/^Summarize the open escalations\./)).toBeVisible();
  });

  it.each([
    ["a new task", task, "CronCreate", ""],
    [
      "a paused task",
      resumeTask,
      "automations_update",
      "Escalations digest · ",
    ],
  ])(
    "describes the schedule of %s in the server's words",
    (_case, args, toolName, namePrefix) => {
      const schedule = "Every week on Monday, Wednesday and Friday at 8:30 AM";
      renderTask(
        {
          ...args,
          schedule,
          editor_state: {
            mode: "daily_weekly",
            payload: { time_of_day: "08:30", weekdays: [1, 3, 5] },
          },
        },
        toolName
      );
      expect(
        screen.getByText(`${namePrefix}${schedule} · America/New_York`)
      ).toBeVisible();
    }
  );

  it("shows a plugin hook's reason without bidi controls", () => {
    render(
      <ToolApprovalCard
        approval={{
          ...approval,
          request: { ...taskRequest, reason: "Needs\u2066 review." },
        }}
      />
    );
    expect(screen.getByText("Needs review.")).toBeVisible();
  });

  it("sums up the integrations and skills on one line", () => {
    renderTask();

    expect(
      screen.getByRole("button", { name: "2 integrations, some need sign-in" })
    ).toHaveTextContent("2 integrations");
    expect(screen.getByRole("button", { name: "1 skill" })).toBeVisible();
    const decisions = screen.getByRole("button", {
      name: taskCopy.approve.create.ariaLabel,
    }).parentElement;
    expect(decisions?.parentElement).toContainElement(
      screen.getByRole("button", { name: "1 skill" })
    );
    // The items show only in the popovers.
    expect(screen.queryByText("Slack")).not.toBeInTheDocument();
    expect(screen.queryByText("weekly-report")).not.toBeInTheDocument();
  });

  it("names the integrations without a warning when none needs sign-in", () => {
    renderTask({
      ...task,
      integrations: task.integrations?.map((integration) => ({
        ...integration,
        needs_sign_in: false,
      })),
    });
    expect(
      screen.getByRole("button", { name: "2 integrations" })
    ).toBeVisible();
  });

  it("opens the integrations with their logos and sign-in state from the keyboard", async () => {
    const user = setupUser();
    renderTask();

    screen.getByRole("button", { name: /^2 integrations/ }).focus();
    await user.keyboard("{Enter}");

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Slack")).toBeVisible();
    expect(within(dialog).getByText("Linear")).toBeVisible();
    expect(within(dialog).getByText("Linear needs sign-in.")).toBeVisible();
    // Each row is the logo and the name; the action policies stay on the
    // task page.
    expect(within(dialog).queryByText(/ allow · /)).not.toBeInTheDocument();
  });

  it("opens the skills with their descriptions on click", async () => {
    renderTask();

    await setupUser().click(screen.getByRole("button", { name: "1 skill" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("weekly-report")).toBeVisible();
    expect(within(dialog).getByText("Writes the weekly report")).toBeVisible();
  });

  it("shows two lines of a long prompt until Show more, and expands only the prompt", async () => {
    jest.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(200);
    const user = setupUser();
    renderTask();
    const text = screen.getByText(/^Summarize the open escalations\./);
    // The prompt keeps its line breaks.
    expect(text.textContent).toBe(prompt);
    expect(text).toHaveClass("overflow-hidden");
    expect(text).toHaveStyle({ WebkitLineClamp: "2" });
    // The preview keeps the line breaks too.
    expect(text.parentElement).toHaveClass("whitespace-pre-wrap");

    const showMore = screen.getByRole("button", {
      name: messages.common.payloadView.showMore.button,
    });
    expect(showMore).toHaveAttribute("aria-expanded", "false");
    await user.click(showMore);

    expect(text).not.toHaveClass("overflow-hidden");
    expect(text.parentElement).toHaveClass("whitespace-pre-wrap");
    expect(
      screen.getByRole("button", {
        name: messages.common.payloadView.showLess.button,
      })
    ).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Every 2 hours · America/New_York")).toBeVisible();
    expect(screen.getByRole("button", { name: "1 skill" })).toBeVisible();
  });

  it("leaves out empty lists", () => {
    renderTask({ ...task, integrations: [], skills: [] });
    expect(
      screen.queryByRole("button", { name: /integration/ })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /skill/ })
    ).not.toBeInTheDocument();
  });

  it.each([
    ["a new task", task],
    ["a paused task", resumeTask],
  ])(
    "says that the integrations and skills of %s could not load",
    (_case, args) => {
      renderTask(
        { ...args, integrations: null, skills: null },
        args === task ? "CronCreate" : "automations_update"
      );
      const integrationsFailed = screen.getByText(
        taskCopy.integrations.loadFailed
      );
      const skillsFailed = screen.getByText(taskCopy.skills.loadFailed);
      expect(integrationsFailed).toBeVisible();
      expect(skillsFailed.parentElement).toBe(integrationsFailed.parentElement);
      expect(
        screen.queryByRole("button", { name: /skill/ })
      ).not.toBeInTheDocument();
    }
  );

  it("leaves a record that opens onto the schedule, the prompt and the summary", async () => {
    render(
      <ToolApprovalCard
        approval={{ ...approval, request: taskRequest, status: "approved" }}
      />
    );
    const recordText = "Approved: Create scheduled task";
    expect(screen.getByRole("status")).toHaveTextContent(recordText);
    const recordTitle = screen
      .getAllByText(recordText)
      .find((element) => !element.closest('[role="status"]'));
    expect(recordTitle).toHaveClass("truncate");

    await setupUser().click(
      screen.getByRole("button", { name: `Expand ${recordText}` })
    );

    expect(screen.getByText("Every 2 hours · America/New_York")).toBeVisible();
    expect(screen.getByText(/^Summarize the open escalations\./)).toBeVisible();
    expect(screen.getByRole("button", { name: "1 skill" })).toBeVisible();
  });

  it("keeps the task link in the record of a resume request", async () => {
    render(
      <ToolApprovalCard
        approval={{
          ...approval,
          request: {
            ...taskRequest,
            tool_name: "automations_update",
            arguments: resumeTask,
          },
          status: "approved",
        }}
      />
    );
    await setupUser().click(
      screen.getByRole("button", {
        name: "Expand Approved: Resume scheduled task",
      })
    );

    expect(
      screen.getByRole("link", { name: taskCopy.openTask })
    ).toHaveAttribute("href", `/app/scheduled-tasks/${taskId}`);
  });

  it("gives a built-in skill the icon that the Customize page shows", async () => {
    renderTask({
      ...task,
      skills: [
        {
          id: "builtin-1",
          name: "weekly-report",
          description: null,
          source: "builtin",
        },
      ],
    });
    await setupUser().click(screen.getByRole("button", { name: "1 skill" }));
    const dialog = await screen.findByRole("dialog");
    const skillPaths = Array.from(dialog.querySelectorAll("svg path")).map(
      (path) => path.getAttribute("d")
    );
    const { container } = render(<SvgBlocks />);
    const blockPaths = Array.from(container.querySelectorAll("path")).map(
      (path) => path.getAttribute("d")
    );
    expect(skillPaths).toEqual(blockPaths);
  });

  it("asks to resume a paused task, with a link to its page", async () => {
    const fetchMock = respond(200, decided("APPROVED"));
    renderTask(resumeTask, "automations_update");

    expect(screen.getByRole("status")).toHaveTextContent(
      "Approval requested: Resume scheduled task"
    );
    // A paused task is named before its schedule.
    expect(
      screen.getByText("Escalations digest · Every 2 hours · America/New_York")
    ).toBeVisible();
    const taskLink = screen.getByRole("link", { name: taskCopy.openTask });
    expect(taskLink).toHaveAttribute("href", `/app/scheduled-tasks/${taskId}`);
    expect(
      screen.queryByRole("button", { name: copy.approveChat.tooltip })
    ).not.toBeInTheDocument();

    const resume = screen.getByRole("button", {
      name: taskCopy.approve.resume.ariaLabel,
    });
    expect(resume).toHaveTextContent(taskCopy.approve.resume.button);
    await setupUser().click(resume);

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/chat/approvals/approval-1/decision",
        expect.objectContaining({
          body: JSON.stringify({ decision: "approve_once" }),
        })
      )
    );
  });

  it.each([
    [
      "an integration without a sign-in state",
      { ...task, integrations: [{ id: 7, name: "Slack" }] },
      "CronCreate",
    ],
    [
      "a resume request without a task id",
      { ...task, kind: "scheduled_task_resume" },
      "automations_update",
    ],
    [
      "a resume request whose task id is not a UUID",
      { ...resumeTask, task_id: "../admin" },
      "automations_update",
    ],
    [
      "a skill without a source",
      {
        ...task,
        skills: [{ id: "skill-1", name: "weekly-report", description: null }],
      },
      "CronCreate",
    ],
    [
      "a task payload of an integration tool",
      task,
      "mcp__3__github__create_issue",
    ],
    ["a resume payload of a create tool", resumeTask, "CronCreate"],
    ["a create payload of the update tool", task, "automations_update"],
  ])("shows the generic payload for %s", (_case, args, toolName) => {
    renderTask(args, toolName);

    expect(
      screen.getByRole("button", {
        name: /^Approval requested: Create scheduled task: Escalations digest/,
      })
    ).toBeInTheDocument();
    expect(screen.getByText("kind")).toBeVisible();
    expect(
      screen.getByRole("button", { name: copy.approveOnce.ariaLabel })
    ).toBeVisible();
  });

  it("creates the task with a one-time approval and offers no approval for the chat", async () => {
    const fetchMock = respond(200, decided("APPROVED"));
    renderTask();

    expect(
      screen.queryByRole("button", { name: copy.approveChat.tooltip })
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: taskCopy.openTask })).toBeNull();
    const create = screen.getByRole("button", {
      name: taskCopy.approve.create.ariaLabel,
    });
    expect(create).toHaveTextContent(taskCopy.approve.create.button);
    await setupUser().click(create);

    await waitFor(() =>
      expect(useToolRequestUi.getState().localStatuses.get("approval-1")).toBe(
        "approved"
      )
    );
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/chat/approvals/approval-1/decision",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ decision: "approve_once" }),
      })
    );
  });
});
