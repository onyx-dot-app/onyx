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
import {
  type LocalApprovalDecision,
  useToolRequestUi,
} from "@/lib/chat/toolApprovals";
import {
  PacketType,
  ToolApprovalRequest,
} from "@/app/app/services/streamingModels";
import type { ApprovalDecisionResponse } from "@/lib/chat/types";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  followChatStream,
  refreshChatSession,
} from "@/lib/chat/settleChatSession";
import { toast } from "@opal/layouts";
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
  refreshChatSession: jest.fn(
    jest.requireActual("@/lib/chat/settleChatSession").refreshChatSession
  ),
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
    latest_response_status: processing ? "running" : "complete",
    approvals_version: "2",
  };
}

const copy = messages.common.approvalCard;

/** The card's live region. The header's running loader is also a status, but
 *  it has the name "Loading". */
function announcement(): HTMLElement {
  return screen.getByRole("status", { name: "" });
}

/** The status that this client recorded for the request after a decision. */
function expectLocalStatus(status: LocalApprovalDecision) {
  expect(useToolRequestUi.getState().localStatuses.get("approval-1")).toBe(
    status
  );
}

const request: ToolApprovalRequest = {
  type: PacketType.TOOL_APPROVAL_REQUEST,
  approval_id: "approval-1",
  tool_call_id: "call-1",
  tool_name: "mcp__github__create_issue",
  display_name: "Create issue",
  arguments: { title: "Fix login", labels: ["bug", "p1"] },
  agent_name: null,
};

/** Status reads of the chat's status subscriber, as the chat queue mounts it. */
const statusReads = jest.fn(async () => status(false));

/** A waiting card, with the chat's status subscriber that a decision can
 * read. */
function Harness({ agentName = null }: { agentName?: string | null }) {
  useSWR(SWR_KEYS.chatSessionStatus("session"), statusReads, {
    revalidateOnMount: false,
  });
  return <ToolApprovalCard request={{ ...request, agent_name: agentName }} />;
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

let toastInfo: jest.SpyInstance;

beforeEach(() => {
  toastInfo = jest.spyOn(toast, "info");
  jest.mocked(refreshChatSession).mockClear();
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
  it("names the tool and shows the arguments", async () => {
    render(<Harness />);

    expect(announcement()).toHaveTextContent(
      "Approval requested: Create issue"
    );
    expect(screen.getByText("Onyx wants to run Create issue")).toBeVisible();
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

    await waitFor(() => expectLocalStatus("approved"));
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

    await waitFor(() => expectLocalStatus("approved"));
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

      await waitFor(() => expectLocalStatus("closed"));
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
    <ToolApprovalCard request={{ ...request, can_approve_for_chat: false }} />
  );
  expect(
    screen.queryByRole("button", { name: copy.approveChat.tooltip })
  ).not.toBeInTheDocument();
});

test("a plugin hook's reason for asking shows on the card", async () => {
  render(
    <ToolApprovalCard
      request={{
        ...request,
        can_approve_for_chat: false,
        reason: "Confirm the issue's labels.",
      }}
    />
  );
  expect(screen.getByText("Confirm the issue's labels.")).toBeInTheDocument();
});

test("a plugin hook's reason shows without bidi controls", async () => {
  render(
    <ToolApprovalCard
      request={{ ...request, reason: "Confirm\u202E the labels." }}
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

    await waitFor(() => expectLocalStatus("approved"));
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

    await waitFor(() => expectLocalStatus("disabled"));
  });

  it.each([409, 404])(
    "closes the request without the raw detail for a %s response",
    async (code) => {
      jest.mocked(readChatSessionStatus).mockResolvedValue(status(false));
      jest.mocked(refreshChatSession).mockImplementationOnce(async () => {});
      respond(code, { detail: "raw backend detail" });
      render(<Harness />);

      await clickApprove();

      await waitFor(() => expectLocalStatus("closed"));
      expect(screen.queryByText("raw backend detail")).not.toBeInTheDocument();
      // The chat loads its saved state once, and says why the card left.
      await waitFor(() =>
        expect(refreshChatSession).toHaveBeenCalledWith(
          "session",
          expect.any(String)
        )
      );
      expect(refreshChatSession).toHaveBeenCalledTimes(1);
      expect(toastInfo).toHaveBeenCalledWith(
        messages.chat.requestsDock.resolvedElsewhere.toast
      );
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
      render(<ToolApprovalCard request={request} />);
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
    const first = render(<ToolApprovalCard request={request} />);
    act(() => useToolRequestUi.getState().nudgeRequest("approval-1"));
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    first.unmount();

    render(<ToolApprovalCard request={request} />);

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

  it("offers approval for the command, not for the chat, and posts it", async () => {
    const fetchMock = respond(200, decided("APPROVED", "COMMAND_GRANT"));
    render(<ToolApprovalCard request={commandRequest} />);

    expect(announcement()).toHaveTextContent(
      "Approval requested: Create issue in GitHub"
    );
    expect(screen.getByText("/repos/acme/app/issues")).toBeVisible();
    expect(screen.getByText("https://api.github.com")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: copy.approveChat.tooltip })
    ).not.toBeInTheDocument();

    await setupUser().click(
      screen.getByRole("button", { name: copy.approveCommand.tooltip })
    );

    await waitFor(() => expectLocalStatus("approved"));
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
        request={{ ...commandRequest, expires_at: "2099-01-01T00:00:00Z" }}
      />
    );

    expect(
      screen.getByText(/^Approve by \d{1,2}:\d{2}\s?[AP]M$/)
    ).toBeVisible();
    expect(announcement()).toHaveTextContent(
      /^Approval requested: Create issue in GitHub\. Approve by \d{1,2}:\d{2}\s?[AP]M$/
    );
  });

  it("offers no wider approval for a request that asks each time", () => {
    render(
      <ToolApprovalCard
        request={{ ...commandRequest, can_approve_for_command: false }}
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
        needs_sign_in: false,
      },
      {
        id: 8,
        name: "Linear",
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
    display_name: "Create automation: Escalations digest",
    arguments: { ...task },
    can_approve_for_chat: false,
  };

  function renderTask(
    args: Record<string, unknown> = { ...task },
    toolName = "CronCreate"
  ) {
    return render(
      <ToolApprovalCard
        request={{ ...taskRequest, tool_name: toolName, arguments: args }}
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

    expect(announcement()).toHaveTextContent(
      "Approval requested: Create automation"
    );
    expect(screen.getByText("Every 2 hours · America/New_York")).toBeVisible();
    // The headline stays on one line; a cut one shows in a tooltip.
    expect(screen.getByText("Onyx wants to create an automation")).toHaveClass(
      "truncate"
    );
    expect(screen.getByText("Every 2 hours · America/New_York")).toHaveClass(
      "font-secondary-body"
    );
    // The card folds, as every request card does, and starts open.
    expect(screen.getByRole("button", { name: /^Fold / })).toBeInTheDocument();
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
        request={{ ...taskRequest, reason: "Needs\u2066 review." }}
      />
    );
    expect(screen.getByText("Needs review.")).toBeVisible();
  });

  it("sums up the integrations and skills on one line", () => {
    renderTask();

    expect(
      screen.getByRole("button", { name: "2 integrations, some need sign-in" })
    ).toHaveTextContent("2 integrations");
    const skills = screen.getByRole("button", { name: "1 skill" });
    expect(skills).toBeVisible();
    expect(skills.closest(".flex-row")).toContainElement(
      screen.getByRole("button", { name: "2 integrations, some need sign-in" })
    );
    // The summary sits above the decisions.
    expect(
      skills.compareDocumentPosition(
        screen.getByRole("button", { name: "Reject this action" })
      ) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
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

    expect(announcement()).toHaveTextContent(
      "Approval requested: Resume automation"
    );
    // A paused task is named before its schedule.
    expect(
      screen.getByText("Escalations digest · Every 2 hours · America/New_York")
    ).toBeVisible();
    const taskLink = screen.getByRole("link", { name: taskCopy.openTask });
    expect(taskLink).toHaveAttribute("href", `/app/automations/${taskId}`);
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
      "mcp__github__create_issue",
    ],
    ["a resume payload of a create tool", resumeTask, "CronCreate"],
    ["a create payload of the update tool", task, "automations_update"],
  ])("shows the generic payload for %s", async (_case, args, toolName) => {
    renderTask(args, toolName);

    expect(announcement()).toHaveTextContent(
      "Approval requested: Create automation: Escalations digest"
    );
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

describe("A publish of a hosted page's data requests", () => {
  const pageCopy = messages.chat.hostedPage.requestsApproval;
  const approval = {
    kind: "hosted_page_requests",
    page: "Sales dashboard",
    requests: [
      {
        name: "open_issues",
        app: "GitHub",
        action: "List issues",
        arguments: { repo: "onyx", state: "open" },
        integration_id: 7,
        action_id: 31,
      },
      {
        name: "team",
        app: "Linear",
        action: "List members",
        arguments: {},
        integration_id: 8,
        action_id: 40,
      },
    ],
    artifact_id: "5b1d2c3e-0000-4000-8000-000000000000",
    version: 3,
  };

  function renderPublish(
    args: Record<string, unknown> = approval,
    toolName = "host_page"
  ) {
    return render(
      <ToolApprovalCard
        request={{
          ...request,
          tool_name: toolName,
          display_name: "Publish data requests",
          arguments: args,
          can_approve_for_chat: false,
        }}
      />
    );
  }

  it("names the page and lists each request with its app, action and arguments", () => {
    renderPublish();

    expect(announcement()).toHaveTextContent(
      "Approval requested: Publish data requests"
    );
    expect(
      screen.getByText(
        "Onyx wants to publish data requests for Sales dashboard"
      )
    ).toBeVisible();
    expect(screen.getByText(pageCopy.description)).toBeVisible();
    const items = within(
      screen.getByRole("list", { name: "Data requests" })
    ).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]!).getByText("open_issues")).toBeVisible();
    expect(within(items[0]!).getByText("List issues in GitHub")).toBeVisible();
    expect(within(items[0]!).getByText("repo")).toBeVisible();
    expect(within(items[0]!).getByText("onyx")).toBeVisible();
    expect(within(items[0]!).getByText("open")).toBeVisible();
    expect(within(items[1]!).getByText("List members in Linear")).toBeVisible();
    // The ids are the server's own: the card shows names.
    expect(screen.queryByText("integration_id")).toBeNull();
    expect(screen.queryByText(approval.artifact_id)).toBeNull();
  });

  it("shows the same card for a list that comes with a version of a page", () => {
    renderPublish(approval, "publish_page_version");

    expect(
      screen.getByText(
        "Onyx wants to publish data requests for Sales dashboard"
      )
    ).toBeVisible();
    expect(screen.getByRole("list", { name: "Data requests" })).toBeVisible();
  });

  it("shows an argument that is null, which each run sends", () => {
    renderPublish({
      ...approval,
      requests: [{ ...approval.requests[0], arguments: { assignee: null } }],
    });

    const item = screen.getByRole("listitem");
    expect(within(item).getByText("assignee")).toBeVisible();
    expect(within(item).getByText("null")).toBeVisible();
  });

  it("offers to publish or to reject, and no approval for the rest of the chat", async () => {
    const fetchMock = respond(200, decided("APPROVED"));
    renderPublish();

    for (const scope of [copy.approveChat, copy.approveSession])
      expect(
        screen.queryByRole("button", { name: scope.tooltip })
      ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: copy.reject.ariaLabel })
    ).toBeEnabled();
    await setupUser().click(
      screen.getByRole("button", { name: "Publish these data requests" })
    );
    await waitFor(() => expectLocalStatus("approved"));
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]!.body))).toEqual(
      expect.objectContaining({ decision: "approve_once" })
    );
  });

  it("says that an empty list removes the page's data requests", () => {
    renderPublish({ ...approval, requests: [] });

    expect(screen.getByText(pageCopy.removeAll)).toBeVisible();
    expect(screen.queryByText(pageCopy.description)).toBeNull();
    expect(screen.queryByRole("list", { name: "Data requests" })).toBeNull();
  });

  it("shows the page's name and the requests' names without bidi controls", () => {
    renderPublish({
      ...approval,
      page: "Sales\u202e dashboard",
      requests: [{ ...approval.requests[0], action: "List\u202e issues" }],
    });

    expect(
      screen.getByText(
        "Onyx wants to publish data requests for Sales dashboard"
      )
    ).toBeVisible();
    expect(screen.getByText("List issues in GitHub")).toBeVisible();
  });

  it.each([
    ["another tool's request of that kind", approval, "mcp__pages__host_page"],
    [
      "a list with a request that has no app",
      { ...approval, requests: [{ name: "open_issues", arguments: {} }] },
      "host_page",
    ],
    ["no list", { kind: "hosted_page_requests", page: "Sales" }, "host_page"],
  ])("shows %s as a plain request", (_case, args, toolName) => {
    renderPublish(args, toolName);

    expect(
      screen.getByText("Onyx wants to run Publish data requests")
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Publish these data requests" })
    ).toBeNull();
    expect(screen.getByText("kind")).toBeVisible();
  });
});
