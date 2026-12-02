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
    // The saved copy is the earlier parked snapshot.
    jest
      .mocked(processRawChatHistory)
      .mockReturnValue(new Map([[2, answer([asked])]]));
    respond(200, decided("APPROVED", "USER", null));
    render(<Harness />);

    await clickApprove();
    await waitFor(() => expect(fetchSettledChatSession).toHaveBeenCalled());
    // Another decision's continuation takes the answer and writes it.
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

      // A second nudge removes the class for one frame to restart the shake.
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
  const runs = [
    "2026-12-07T14:00:00Z",
    "2026-12-07T16:00:00Z",
    "2026-12-07T18:00:00Z",
  ];
  const prompt = "Summarize the open escalations.\n\nGroup them by customer.";
  const task: ScheduledTaskApproval = {
    kind: "scheduled_task_create",
    name: "Escalations digest",
    prompt,
    schedule: "Every 2 hours",
    editor_state: { mode: "interval", payload: { unit: "hours", every: 2 } },
    timezone: zone,
    next_runs: runs,
    integrations: [
      {
        id: 7,
        name: "Slack",
        app_type: "SLACK",
        needs_sign_in: false,
        allowed: 2,
        ask: 1,
        blocked: 0,
      },
      {
        id: 8,
        name: "Linear",
        app_type: "LINEAR",
        needs_sign_in: true,
        allowed: 0,
        ask: 3,
        blocked: 1,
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
  const header =
    /^Approval requested: Create the scheduled task “Escalations digest”/;

  function renderTask(args: Record<string, unknown> = { ...task }) {
    return render(
      <ToolApprovalCard
        approval={{
          ...approval,
          request: { ...taskRequest, arguments: args },
        }}
      />
    );
  }

  function inZone(iso: string): string {
    return new Intl.DateTimeFormat("en", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: zone,
    }).format(new Date(iso));
  }

  it("shows the schedule in the header, also while collapsed", async () => {
    renderTask();
    const trigger = screen.getByRole("button", { name: header });
    expect(trigger).toHaveAccessibleDescription(
      "Every 2 hours · America/New_York"
    );

    await setupUser().click(trigger);

    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("Every 2 hours · America/New_York")).toBeVisible();
  });

  it("shows the server's description for a schedule the editor cannot show", () => {
    renderTask({ ...task, editor_state: null, schedule: "Every 2nd Monday" });
    expect(
      screen.getByText("Every 2nd Monday · America/New_York")
    ).toBeVisible();
  });

  it("shows an advanced rule in the server's words, not as cron", () => {
    renderTask({
      ...task,
      editor_state: { mode: "advanced", payload: { cron: "0 9 * * 1-5" } },
      schedule: "Every weekday at 9:00 AM",
    });
    expect(
      screen.getByText("Every weekday at 9:00 AM · America/New_York")
    ).toBeVisible();
    expect(screen.queryByText(/^Cron:/)).not.toBeInTheDocument();
  });

  it("shows the next run, the prompt, the integrations and the skills", () => {
    renderTask();

    expect(screen.getByText(taskCopy.nextRun)).toBeVisible();
    expect(screen.getByText(inZone(runs[0]!))).toBeVisible();
    expect(screen.getByText(/^Summarize the open escalations\./)).toBeVisible();
    expect(screen.getByText("Integrations (2)")).toBeVisible();
    expect(screen.getByRole("button", { name: "Slack" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Linear" })).toBeVisible();
    expect(screen.getByText(taskCopy.integrations.note)).toBeVisible();
    expect(screen.getByText("Skills (1)")).toBeVisible();
    expect(screen.getByRole("button", { name: "weekly-report" })).toBeVisible();
    expect(
      screen.getByText(messages.scheduledTasks.editor.description)
    ).toBeVisible();
  });

  it("lists the next runs in a popover", async () => {
    renderTask();

    await setupUser().click(
      screen.getByRole("button", { name: taskCopy.nextRuns.button })
    );

    const dialog = await screen.findByRole("dialog");
    for (const run of runs) {
      expect(within(dialog).getByText(inZone(run))).toBeVisible();
    }
    expect(within(dialog).getByText("Times in America/New_York")).toBeVisible();
  });

  it("opens an integration's policy counts and sign-in state from the keyboard", async () => {
    const user = setupUser();
    renderTask();

    screen.getByRole("button", { name: "Linear" }).focus();
    await user.keyboard("{Enter}");

    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText("0 allow · 3 ask · 1 blocked")
    ).toBeVisible();
    expect(within(dialog).getByText("Linear needs sign-in.")).toBeVisible();
  });

  it("opens a skill's description on click", async () => {
    renderTask();

    await setupUser().click(
      screen.getByRole("button", { name: "weekly-report" })
    );

    expect(
      within(await screen.findByRole("dialog")).getByText(
        "Writes the weekly report"
      )
    ).toBeVisible();
  });

  it("shows all integrations after a click on the +N tag", async () => {
    const many = Array.from({ length: 8 }, (_, index) => ({
      id: index + 1,
      name: `App ${index + 1}`,
      app_type: null,
      needs_sign_in: false,
      allowed: 1,
      ask: 0,
      blocked: 0,
    }));
    renderTask({ ...task, integrations: many });
    expect(
      screen.queryByRole("button", { name: "App 8" })
    ).not.toBeInTheDocument();

    await setupUser().click(screen.getByRole("button", { name: "+2" }));

    expect(screen.getByRole("button", { name: "App 8" })).toBeVisible();
  });

  it("clamps a long prompt to three lines until Show more", async () => {
    jest.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(200);
    const user = setupUser();
    renderTask();
    const text = screen.getByText(/^Summarize the open escalations\./);
    // The prompt keeps its line breaks.
    expect(text.textContent).toBe(prompt);
    expect(text).toHaveClass("overflow-hidden");

    await user.click(
      screen.getByRole("button", {
        name: messages.common.payloadView.showMore.button,
      })
    );

    expect(text).not.toHaveClass("overflow-hidden");
    await user.click(
      screen.getByRole("button", {
        name: messages.common.payloadView.showLess.button,
      })
    );
    expect(text).toHaveClass("overflow-hidden");
  });

  it("says when a list is empty and when the server could not read it", () => {
    const { unmount } = renderTask({ ...task, integrations: [], skills: [] });
    expect(screen.getByText("Integrations")).toBeVisible();
    expect(screen.getByText("Skills")).toBeVisible();
    expect(screen.getAllByText(taskCopy.none)).toHaveLength(2);
    unmount();

    renderTask({ ...task, integrations: null, skills: null });
    expect(screen.getByText(taskCopy.integrations.all)).toBeVisible();
    expect(screen.queryByText(/^Skills/)).not.toBeInTheDocument();
  });

  it("says that a paused task's integrations could not load", () => {
    renderTask({
      ...task,
      kind: "scheduled_task_resume",
      task_id: "6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b",
      integrations: null,
    });
    expect(screen.getByText(taskCopy.integrations.loadFailed)).toBeVisible();
    expect(
      screen.queryByText(taskCopy.integrations.all)
    ).not.toBeInTheDocument();
  });

  it("leaves a record that opens onto the schedule and the task", async () => {
    render(
      <ToolApprovalCard
        approval={{ ...approval, request: taskRequest, status: "approved" }}
      />
    );
    const recordText =
      "Approved: Create the scheduled task “Escalations digest”";
    expect(screen.getByRole("status")).toHaveTextContent(recordText);

    await setupUser().click(
      screen.getByRole("button", { name: `Expand ${recordText}` })
    );

    expect(screen.getByText("Every 2 hours · America/New_York")).toBeVisible();
    expect(screen.getByRole("button", { name: "Slack" })).toBeVisible();
    // The note about later changes only helps before the decision.
    expect(
      screen.queryByText(taskCopy.integrations.note)
    ).not.toBeInTheDocument();
  });

  it("gives a built-in skill the icon that the Customize page shows", () => {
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
    const tag = screen.getByText("weekly-report").closest(".opal-tag");
    if (!(tag instanceof HTMLElement)) throw new Error("no skill tag");
    const tagPaths = Array.from(tag.querySelectorAll("svg path")).map((path) =>
      path.getAttribute("d")
    );
    const { container } = render(<SvgBlocks />);
    const blockPaths = Array.from(container.querySelectorAll("path")).map(
      (path) => path.getAttribute("d")
    );
    expect(tagPaths).toEqual(blockPaths);
  });

  it("asks to resume a paused task, with a link to its page", async () => {
    const taskId = "6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b";
    const fetchMock = respond(200, decided("APPROVED"));
    renderTask({ ...task, kind: "scheduled_task_resume", task_id: taskId });

    expect(
      screen.getByRole("button", {
        name: /^Approval requested: Resume the scheduled task “Escalations digest”/,
      })
    ).toBeInTheDocument();
    const taskLink = screen.getByRole("link", { name: taskCopy.openTask });
    expect(taskLink).toHaveAttribute("href", `/app/scheduled-tasks/${taskId}`);
    // The link reads as an action, as other inline chat actions do.
    expect(taskLink.querySelector("svg")).not.toBeNull();
    expect(
      screen.queryByText(taskCopy.integrations.note)
    ).not.toBeInTheDocument();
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
      "an integration without counts",
      { integrations: [{ id: 7, name: "Slack" }] },
    ],
    ["a resume request without a task id", { kind: "scheduled_task_resume" }],
    [
      "a resume request whose task id is not a UUID",
      { kind: "scheduled_task_resume", task_id: "../admin" },
    ],
    [
      "a skill without a source",
      { skills: [{ id: "skill-1", name: "weekly-report", description: null }] },
    ],
  ])("shows the generic payload for %s", (_case, change) => {
    renderTask({ ...task, ...change });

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
