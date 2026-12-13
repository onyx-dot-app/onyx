import { beforeEach, describe, expect, it, jest } from "@jest/globals";
import type { Mock } from "jest-mock";
import type { ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render as renderView,
  waitFor,
  within,
} from "@testing-library/react-native";
import { PortalHost } from "@rn-primitives/portal";
import { StyleSheet } from "react-native";

import { postApprovalDecision } from "@/api/chat/approvals";
import { ApiError } from "@/api/errors";
import type { Message } from "@/chat/interfaces";
import {
  Packet,
  PacketType,
  StopReason,
  ToolApprovalRequest,
} from "@/chat/streamingModels";
import {
  ApprovalDecision,
  ApprovalStatus,
  ToolApproval,
  useToolApprovalUi,
} from "@/chat/toolApprovals";
import { MessageRow } from "@/components/chat/MessageRow";
import { ToolApprovalCard } from "@/components/chat/ToolApprovalCard";
import SvgArrowRight from "@/icons/arrow-right";
import SvgPlug from "@/icons/plug";
import {
  recoverChatSession,
  watchBackgroundAgents,
} from "@/hooks/useChatSessionController";
import { useChatSessionStore } from "@/state/chatSessionStore";
import { useSession } from "@/state/session";
import { openUrl } from "@/chat/openSource";

jest.mock("@/api/chat/approvals", () => ({ postApprovalDecision: jest.fn() }));
jest.mock("@/hooks/useChatSessionController", () => ({
  recoverChatSession: jest.fn(),
  watchBackgroundAgents: jest.fn(),
}));
// These reach native modules that jest cannot load.
jest.mock("@/state/storage");
jest.mock("@/components/chat/StreamingMarkdown", () => ({}));
jest.mock("@/chat/openSource", () => ({ openUrl: jest.fn() }));
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }),
}));

const postMock = postApprovalDecision as unknown as Mock<
  (
    approvalId: string,
    decision: string,
  ) => Promise<{
    decision: string;
    decided_via?: string;
    continuation: { stream_id: number; response_ids: number[] } | null;
  }>
>;

const request: ToolApprovalRequest = {
  type: "tool_approval_request",
  approval_id: "a1",
  tool_call_id: "c1",
  tool_name: "lookup",
  display_name: "Lookup",
  arguments: { query: "weather", limit: 3, filters: { site: "docs" } },
};

function render(element: ReactElement) {
  return renderView(
    <QueryClientProvider client={new QueryClient()}>
      {element}
      <PortalHost />
    </QueryClientProvider>,
  );
}

function approval(status: ApprovalStatus = "pending"): ToolApproval {
  return { turnIndex: 0, request, status };
}

describe("ToolApprovalCard", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useToolApprovalUi.setState({ localStatuses: new Map(), nudgeSeq: 0 });
  });

  it("shows a pending request with its arguments and decisions", () => {
    const view = render(<ToolApprovalCard approval={approval()} />);

    expect(view.getByText("Approval requested: Lookup")).toBeTruthy();
    expect(view.getByText("query")).toBeTruthy();
    expect(view.getByText("weather")).toBeTruthy();
    expect(view.getByText("3")).toBeTruthy();
    expect(view.getByText(/"site": "docs"/)).toBeTruthy();
    expect(view.getByLabelText("Approve this action once")).toBeTruthy();
    expect(
      view.getByLabelText(
        "Approve now and run this tool without asking again for the rest of this chat",
      ),
    ).toBeTruthy();
    expect(view.getByLabelText("Reject this action")).toBeTruthy();
  });

  it("shows the headline and arguments without bidi controls", () => {
    const view = render(
      <ToolApprovalCard
        approval={{
          turnIndex: 0,
          request: {
            ...request,
            display_name: "Look\u202Eup",
            arguments: { "qu\u2066ery": "wea\u200Fther" },
          },
          status: "pending",
        }}
      />,
    );
    expect(view.getByText("Approval requested: Lookup")).toBeTruthy();
    expect(view.getByText("query")).toBeTruthy();
    expect(view.getByText("weather")).toBeTruthy();
  });

  it("shows and speaks a hook's reason without bidi controls", () => {
    const view = render(
      <ToolApprovalCard
        approval={{
          turnIndex: 0,
          request: { ...request, reason: "Checks\u202E the query." },
          status: "pending",
        }}
      />,
    );
    expect(view.getByText("Checks the query.")).toBeTruthy();
    expect(
      view.getByLabelText("Approval requested: Lookup. Checks the query."),
    ).toBeTruthy();
  });

  it("offers no approval for the chat when the action asks each time", () => {
    const view = render(
      <ToolApprovalCard
        approval={{
          turnIndex: 0,
          request: { ...request, can_approve_for_chat: false },
          status: "pending",
        }}
      />,
    );

    expect(view.getByText("Approve once")).toBeTruthy();
    expect(view.queryByText("Approve for this chat")).toBeNull();
  });

  it("offers approval for the command when the server allows it", async () => {
    postMock.mockResolvedValue({
      decision: "APPROVED",
      decided_via: "COMMAND_GRANT",
      continuation: null,
    });
    const view = render(
      <ToolApprovalCard
        approval={{
          turnIndex: 0,
          request: {
            ...request,
            can_approve_for_chat: false,
            can_approve_for_command: true,
          },
          status: "pending",
        }}
      />,
    );

    expect(view.queryByText("Approve for this chat")).toBeNull();
    fireEvent.press(view.getByText("Approve for this command"));

    await waitFor(() =>
      expect(useToolApprovalUi.getState().localStatuses.get("a1")).toBe(
        "approvedForSession",
      ),
    );
    expect(postMock).toHaveBeenCalledWith("a1", "approve_command");
  });

  it("shows a string argument in full up to 300 characters, as web does", () => {
    const text = "x".repeat(300);
    const view = render(
      <ToolApprovalCard
        approval={{
          turnIndex: 0,
          request: { ...request, arguments: { body: text } },
          status: "pending",
        }}
      />,
    );
    expect(view.getByText(text)).toBeTruthy();
    expect(view.queryByText("Show more")).toBeNull();
  });

  it("records a command grant as approved for this command", () => {
    const view = render(
      <ToolApprovalCard
        approval={{
          turnIndex: 0,
          request: { ...request, can_approve_for_command: true },
          status: "approvedForSession",
        }}
      />,
    );
    expect(view.getByText("Approved for this command: Lookup")).toBeTruthy();
  });

  it.each<[ApprovalStatus, string]>([
    ["approved", "Approved: Lookup"],
    ["approvedForSession", "Approved for this chat: Lookup"],
    ["rejected", "Not approved: Lookup"],
    ["disabled", "Disabled: Lookup"],
    ["closed", "No longer waiting: Lookup"],
  ])("records a %s request on one line", (status, text) => {
    const view = render(<ToolApprovalCard approval={approval(status)} />);
    expect(view.getByText(text)).toBeTruthy();
    expect(view.queryByText("Approve once")).toBeNull();
  });

  it.each<[string, ApprovalDecision, string, string, ApprovalStatus]>([
    [
      "Approve for this chat",
      "approve_session",
      "APPROVED",
      "SESSION_GRANT",
      "approvedForSession",
    ],
    ["Reject", "reject", "REJECTED", "USER", "rejected"],
  ])(
    "%s posts %s and records the %s (%s) decision",
    async (button, decision, serverDecision, decidedVia, status) => {
      postMock.mockResolvedValue({
        decision: serverDecision,
        decided_via: decidedVia,
        continuation: null,
      });
      const view = render(<ToolApprovalCard approval={approval()} />);

      fireEvent.press(view.getByText(button));

      await waitFor(() =>
        expect(useToolApprovalUi.getState().localStatuses.get("a1")).toBe(
          status,
        ),
      );
      expect(postMock).toHaveBeenCalledWith("a1", decision);
    },
  );

  it.each([404, 409])(
    "closes the request when the server answers %i",
    async (statusCode) => {
      postMock.mockRejectedValue(new ApiError({ status: statusCode }));
      const view = render(<ToolApprovalCard approval={approval()} />);

      fireEvent.press(view.getByText("Approve once"));

      await waitFor(() =>
        expect(useToolApprovalUi.getState().localStatuses.get("a1")).toBe(
          "closed",
        ),
      );
      expect(view.queryByText(/Could not submit/)).toBeNull();
    },
  );

  it("names the subagent that asks", () => {
    const view = render(
      <ToolApprovalCard
        approval={{
          ...approval(),
          request: { ...request, agent_name: "Researcher" },
        }}
      />,
    );
    expect(view.getByText("Researcher wants to run Lookup")).toBeTruthy();
    expect(view.getByText("Approval requested: Lookup")).toBeTruthy();
  });

  it("keeps the request actionable after another failure", async () => {
    jest.spyOn(console, "warn").mockImplementation(() => {});
    postMock.mockRejectedValue(new ApiError({ status: 500 }));
    const view = render(<ToolApprovalCard approval={approval()} />);

    fireEvent.press(view.getByText("Reject"));

    expect(
      await view.findByText("Could not submit your decision. Try again."),
    ).toBeTruthy();
    expect(useToolApprovalUi.getState().localStatuses.has("a1")).toBe(false);
    expect(
      view.getByLabelText("Reject this action").props.accessibilityState
        .disabled,
    ).toBe(false);
  });
});

describe("ToolApprovalCard scheduled task approvals", () => {
  const task = {
    kind: "scheduled_task_create",
    name: "Daily digest",
    prompt: "Summarize my unread mail.",
    schedule: "Every day at 9:00 AM",
    editor_state: null,
    timezone: "America/New_York",
    next_runs: ["2026-12-03T14:00:00Z", "2026-12-04T14:00:00Z"],
    integrations: [
      {
        id: 1,
        name: "Gmail",
        needs_sign_in: false,
      },
      {
        id: 2,
        name: "Linear",
        needs_sign_in: true,
      },
      {
        id: 3,
        name: "Team calendar",
        needs_sign_in: false,
      },
    ],
    skills: [
      {
        id: "0b6c1f0e-4d2a-4f4b-9a51-6a3c2f0d9e11",
        source: "builtin",
        name: "triage",
        description: "Sorts mail",
      },
      {
        id: "7e2a9c4d-1b3f-4e5a-8c6d-2f9b0a1e3c47",
        source: "custom",
        name: "digest",
        description: null,
      },
    ],
  };
  const resume = {
    ...task,
    kind: "scheduled_task_resume",
    task_id: "8d3f2c1e-5b7a-4c2d-9e6f-0a1b2c3d4e5f",
  };
  const longPrompt =
    "Read every support channel and group the tickets. ".repeat(4);

  function taskApproval(
    args: Record<string, unknown>,
    status: ApprovalStatus = "pending",
    toolName = args.kind === "scheduled_task_resume"
      ? "automations_update"
      : "CronCreate",
  ): ToolApproval {
    return {
      turnIndex: 0,
      request: {
        ...request,
        tool_name: toolName,
        display_name: "Create the scheduled task “Daily digest”",
        can_approve_for_chat: false,
        arguments: args,
      },
      status,
    };
  }

  beforeEach(() => {
    jest.clearAllMocks();
    useToolApprovalUi.setState({ localStatuses: new Map(), nudgeSeq: 0 });
    useSession.setState({ serverUrl: "https://onyx.example.com" });
  });

  it("shows a compact card: title, schedule, prompt, and the meta line by the buttons", () => {
    const view = render(<ToolApprovalCard approval={taskApproval(task)} />);

    // The prompt names a new task, so the title does not.
    expect(view.getByText("Create scheduled task")).toBeTruthy();
    expect(
      view.getByText("Every day at 9:00 AM · America/New_York"),
    ).toBeTruthy();
    expect(view.queryByText(/Daily digest/)).toBeNull();
    expect(
      view.getByLabelText(
        "Create scheduled task. Every day at 9:00 AM · America/New_York",
      ),
    ).toBeTruthy();
    const integrations = view.getByLabelText("3 integrations, 1 need sign-in");
    expect(within(integrations).UNSAFE_getByType(SvgPlug)).toBeTruthy();
    expect(view.getByLabelText("2 skills")).toBeTruthy();
    expect(view.getByText("Summarize my unread mail.")).toBeTruthy();
    expect(view.getByText("Create")).toBeTruthy();
    expect(view.getByText("Reject")).toBeTruthy();
    for (const gone of [
      "Approve for this chat",
      "Next run",
      "Open task",
      "kind",
      "Each run sends the prompt to a new chat with the default agent.",
    ]) {
      expect(view.queryByText(gone)).toBeNull();
    }
  });

  it("lists the integrations by name, with their sign-in state", () => {
    const view = render(<ToolApprovalCard approval={taskApproval(task)} />);
    expect(view.queryByText("Gmail")).toBeNull();

    fireEvent.press(view.getByLabelText("3 integrations, 1 need sign-in"));

    expect(view.getByText("Integrations")).toBeTruthy();
    for (const name of ["Gmail", "Linear", "Team calendar"]) {
      expect(view.getByText(name)).toBeTruthy();
    }
    expect(view.getByText("Linear needs sign-in.")).toBeTruthy();
    expect(view.queryByText("Gmail needs sign-in.")).toBeNull();
    expect(view.queryByText(/allow/)).toBeNull();
  });

  it("counts the integrations that need sign-in when there are two or more", () => {
    const view = render(
      <ToolApprovalCard
        approval={taskApproval({
          ...task,
          integrations: [
            { id: 1, name: "Google Workspace", needs_sign_in: true },
            { id: 2, name: "Google Workspace", needs_sign_in: true },
          ],
        })}
      />,
    );

    fireEvent.press(view.getByLabelText("2 integrations, 2 need sign-in"));

    expect(view.getByText("2 integrations need sign-in.")).toBeTruthy();
    expect(view.queryByText("Google Workspace needs sign-in.")).toBeNull();
  });

  it("lists the skills with their descriptions", () => {
    const consoleError = jest.spyOn(console, "error");
    const view = render(
      <ToolApprovalCard
        approval={taskApproval({
          ...task,
          skills: [
            ...task.skills,
            { ...task.skills[1], id: "x", name: "triage" },
          ],
        })}
      />,
    );

    fireEvent.press(view.getByLabelText("3 skills"));

    expect(view.getByText("Skills")).toBeTruthy();
    expect(view.getByText("Sorts mail")).toBeTruthy();
    expect(view.getByText("digest")).toBeTruthy();
    expect(view.getAllByText("triage")).toHaveLength(2);
    expect(
      consoleError.mock.calls.some((call) =>
        String(call[0]).includes("same key"),
      ),
    ).toBe(false);
    consoleError.mockRestore();
  });

  function layOutPrompt(view: ReturnType<typeof render>, lineCount: number) {
    const [preview, full] = view.getAllByTestId(/^scheduled-task-prompt/, {
      includeHiddenElements: true,
    });
    fireEvent(preview, "layout", {
      nativeEvent: { layout: { height: 16 * Math.min(lineCount, 2) } },
    });
    fireEvent(full, "layout", {
      nativeEvent: { layout: { height: 16 * lineCount } },
    });
  }

  it("expands only the prompt", () => {
    const view = render(
      <ToolApprovalCard
        approval={taskApproval({ ...task, prompt: longPrompt })}
      />,
    );
    layOutPrompt(view, 4);
    const prompt = view.getByText(longPrompt.trimEnd(), { exact: false });
    expect(prompt.props.numberOfLines).toBe(2);

    fireEvent.press(view.getByText("Show more"));

    expect(prompt.props.numberOfLines).toBeUndefined();
    expect(view.getByText("Show less")).toBeTruthy();
    expect(view.getByLabelText("3 integrations, 1 need sign-in")).toBeTruthy();
  });

  it("shows the prompt, then the integrations and skills in the footer before the buttons", () => {
    const view = render(<ToolApprovalCard approval={taskApproval(task)} />);
    const tree = JSON.stringify(view.toJSON());
    expect(tree.indexOf("Summarize my unread mail.")).toBeLessThan(
      tree.indexOf("3 integrations"),
    );
    expect(tree.indexOf("2 skills")).toBeLessThan(tree.indexOf('Create"'));
    const footer = view.getByTestId("tool-approval-footer");
    expect(
      within(footer).getByLabelText("3 integrations, 1 need sign-in"),
    ).toBeTruthy();
    expect(within(footer).getByLabelText("2 skills")).toBeTruthy();
    expect(within(footer).getByText("Create")).toBeTruthy();
  });

  it("gives each meta line part a 44pt touch target", () => {
    const view = render(<ToolApprovalCard approval={taskApproval(task)} />);
    for (const label of ["3 integrations, 1 need sign-in", "2 skills"]) {
      const style = StyleSheet.flatten(view.getByLabelText(label).props.style);
      expect(style.minHeight).toBeGreaterThanOrEqual(44);
    }
  });

  it("offers no Show more for a prompt that fits in two lines", () => {
    const view = render(<ToolApprovalCard approval={taskApproval(task)} />);
    layOutPrompt(view, 2);
    expect(view.queryByText("Show more")).toBeNull();
  });

  it("offers Show more for a short prompt that wraps past two lines", () => {
    const view = render(
      <ToolApprovalCard
        approval={taskApproval({
          ...task,
          prompt: "每天早上总结我的未读邮件，并按客户和紧急程度分组。",
        })}
      />,
    );
    layOutPrompt(view, 3);
    expect(view.getByText("Show more")).toBeTruthy();
  });

  it.each([task, resume])(
    "names a failed integration lookup ($kind)",
    (args) => {
      const view = render(
        <ToolApprovalCard
          approval={taskApproval({ ...args, integrations: null })}
        />,
      );
      expect(view.getByText("Could not load the integrations")).toBeTruthy();
      expect(view.queryByLabelText(/integrations?,|integrations?$/)).toBeNull();
    },
  );

  it("names a failed skill lookup and leaves out an empty list", () => {
    const empty = render(
      <ToolApprovalCard
        approval={taskApproval({ ...task, integrations: [], skills: null })}
      />,
    );
    expect(empty.queryByText(/integration/i)).toBeNull();
    expect(empty.getByText("Could not load the skills")).toBeTruthy();
    empty.unmount();

    const noSkills = render(
      <ToolApprovalCard approval={taskApproval({ ...task, skills: [] })} />,
    );
    expect(
      noSkills.getByLabelText("3 integrations, 1 need sign-in"),
    ).toBeTruthy();
    expect(noSkills.queryByText(/skill/i)).toBeNull();
  });

  it("asks to resume a paused task and links to its page", async () => {
    postMock.mockResolvedValue({
      decision: "APPROVED",
      decided_via: "USER",
      continuation: null,
    });
    const view = render(<ToolApprovalCard approval={taskApproval(resume)} />);

    expect(view.getByText("Resume scheduled task")).toBeTruthy();
    // A resume names its task in the subtitle, which wraps so that the time zone stays.
    expect(
      view.getByText("Daily digest · Every day at 9:00 AM · America/New_York")
        .props.numberOfLines,
    ).toBeUndefined();
    expect(view.queryByText("Create")).toBeNull();
    // The link sits with the skills, before the buttons.
    const tree = JSON.stringify(view.toJSON());
    expect(tree.indexOf("2 skills")).toBeLessThan(tree.indexOf("Open task"));
    expect(tree.indexOf("Open task")).toBeLessThan(tree.indexOf('Resume"'));
    expect(
      within(view.getByTestId("tool-approval-footer")).getByText("Open task"),
    ).toBeTruthy();
    expect(view.queryByText("Approve for this chat")).toBeNull();

    // A 44pt touch target; the button's Pressable takes the class.
    const openTask = view.getByRole("button", { name: "Open task" });
    expect(openTask.props.className).toContain("min-h-44");
    expect(within(openTask).UNSAFE_getByType(SvgArrowRight)).toBeTruthy();

    fireEvent.press(view.getByText("Open task"));
    expect(openUrl).toHaveBeenCalledWith(
      "https://onyx.example.com/app/scheduled-tasks/8d3f2c1e-5b7a-4c2d-9e6f-0a1b2c3d4e5f",
    );

    fireEvent.press(view.getByLabelText("Resume this scheduled task"));
    await waitFor(() =>
      expect(useToolApprovalUi.getState().localStatuses.get("a1")).toBe(
        "approved",
      ),
    );
    expect(postMock).toHaveBeenCalledWith("a1", "approve_once");
  });

  it("Create approves the request once", async () => {
    postMock.mockResolvedValue({
      decision: "APPROVED",
      decided_via: "USER",
      continuation: null,
    });
    const view = render(<ToolApprovalCard approval={taskApproval(task)} />);

    fireEvent.press(view.getByLabelText("Create this scheduled task"));

    await waitFor(() =>
      expect(useToolApprovalUi.getState().localStatuses.get("a1")).toBe(
        "approved",
      ),
    );
    expect(postMock).toHaveBeenCalledWith("a1", "approve_once");
  });

  it("opens the compact summary from the decided record", () => {
    const view = render(
      <ToolApprovalCard approval={taskApproval(task, "approved")} />,
    );
    const record = view.getByLabelText("Approved: Create scheduled task");
    expect(view.queryByText("Summarize my unread mail.")).toBeNull();

    fireEvent.press(record);

    expect(
      view.getByText("Every day at 9:00 AM · America/New_York"),
    ).toBeTruthy();
    expect(view.getByLabelText("2 skills")).toBeTruthy();
    expect(view.getByText("Summarize my unread mail.")).toBeTruthy();
    expect(view.queryByText("Create")).toBeNull();
  });

  it("keeps the task link in the record of a resume request", () => {
    const view = render(
      <ToolApprovalCard approval={taskApproval(resume, "approved")} />,
    );
    fireEvent.press(view.getByLabelText("Approved: Resume scheduled task"));

    fireEvent.press(view.getByText("Open task"));
    expect(openUrl).toHaveBeenCalledWith(
      "https://onyx.example.com/app/scheduled-tasks/8d3f2c1e-5b7a-4c2d-9e6f-0a1b2c3d4e5f",
    );
  });

  it("shows the task's strings without bidi controls", () => {
    const view = render(
      <ToolApprovalCard
        approval={taskApproval({
          ...resume,
          name: "Daily\u202E digest",
          prompt: "Summarize\u2066 my unread mail.",
        })}
      />,
    );
    expect(
      view.getByText("Daily digest · Every day at 9:00 AM · America/New_York"),
    ).toBeTruthy();
    expect(view.getByText("Summarize my unread mail.")).toBeTruthy();
  });

  it("shows and speaks a hook's reason on a task card", () => {
    const pending = taskApproval(task);
    const view = render(
      <ToolApprovalCard
        approval={{
          ...pending,
          request: { ...pending.request, reason: "Needs\u2066 review." },
        }}
      />,
    );
    expect(view.getByText("Needs review.")).toBeTruthy();
    expect(
      view.getByLabelText(
        "Create scheduled task. Every day at 9:00 AM · America/New_York. Needs review.",
      ),
    ).toBeTruthy();
  });

  it.each<[string, Record<string, unknown>, string | undefined]>([
    ["another kind", { ...task, kind: "artifact_delete" }, undefined],
    ["a missing prompt", { ...task, prompt: undefined }, undefined],
    [
      "a malformed integration",
      { ...task, integrations: [{ id: 1 }] },
      undefined,
    ],
    [
      "a skill with no id",
      { ...task, skills: [{ ...task.skills[0], id: undefined }] },
      undefined,
    ],
    ["next runs that are not strings", { ...task, next_runs: [1] }, undefined],
    [
      "a next run that is not an instant",
      { ...task, next_runs: ["soon"] },
      undefined,
    ],
    [
      "a time zone the device does not know",
      { ...task, timezone: "Mars/Olympus" },
      undefined,
    ],
    [
      "a resume with no task id",
      { ...task, kind: "scheduled_task_resume" },
      undefined,
    ],
    [
      "a resume whose task id is not a UUID",
      { ...resume, task_id: "../admin" },
      undefined,
    ],
    // Only the scheduled task tools get the task card, so Create cannot approve another tool.
    ["a task payload from another tool", task, "mcp_create_task"],
    ["a create payload from the update tool", task, "automations_update"],
    ["a resume payload from a create tool", resume, "automations_create"],
  ])("shows the generic card for %s", (_, args, toolName) => {
    const view = render(
      <ToolApprovalCard approval={taskApproval(args, "pending", toolName)} />,
    );

    expect(
      view.getByText(
        "Approval requested: Create the scheduled task “Daily digest”",
      ),
    ).toBeTruthy();
    expect(view.getByText("kind")).toBeTruthy();
    expect(view.getByText("Approve once")).toBeTruthy();
  });
});

describe("ToolApprovalCard continuation", () => {
  const recoverMock = recoverChatSession as unknown as Mock<
    typeof recoverChatSession
  >;
  const pausedStop: Packet = {
    placement: { turn_index: 0 },
    obj: { type: PacketType.STOP, stop_reason: StopReason.AWAITING_USER },
  };
  const continuation = { stream_id: 40, response_ids: [2] };

  function openPausedResponse(requests: ToolApprovalRequest[]) {
    const node: Message = {
      nodeId: 2,
      messageId: 2,
      parentNodeId: 1,
      type: "assistant",
      message: "",
      files: [],
      packets: [
        ...requests.map((obj) => ({ placement: { turn_index: 0 }, obj })),
        pausedStop,
      ],
    };
    useChatSessionStore.setState({
      currentSessionId: "s",
      sessions: new Map(),
    });
    useChatSessionStore.getState().hydrateSession("s", new Map([[2, node]]));
  }

  beforeEach(() => {
    jest.clearAllMocks();
    useToolApprovalUi.setState({ localStatuses: new Map(), nudgeSeq: 0 });
  });

  it("follows the continuation the decision names while a sibling card still shows", async () => {
    openPausedResponse([request, { ...request, approval_id: "a2" }]);
    postMock.mockResolvedValue({
      decision: "APPROVED",
      decided_via: "SESSION_GRANT",
      continuation,
    });
    const view = render(<ToolApprovalCard approval={approval()} />);

    fireEvent.press(view.getByText("Approve for this chat"));

    await waitFor(() => expect(recoverMock).toHaveBeenCalled());
    expect(recoverMock.mock.calls[0]?.slice(0, 2)).toEqual(["s", continuation]);
  });

  it("watches the background agents after deciding an agent's request", async () => {
    const agentRequest = { ...request, agent_name: "Researcher" };
    openPausedResponse([agentRequest]);
    postMock.mockResolvedValue({
      decision: "APPROVED",
      decided_via: "USER",
      continuation: null,
    });
    const view = render(
      <ToolApprovalCard
        approval={{ turnIndex: 0, request: agentRequest, status: "pending" }}
      />,
    );

    fireEvent.press(view.getByText("Approve once"));

    await waitFor(() => expect(watchBackgroundAgents).toHaveBeenCalled());
    expect(jest.mocked(watchBackgroundAgents).mock.calls[0]?.[0]).toBe("s");
    expect(recoverMock).not.toHaveBeenCalled();
  });

  // With no continuation, another turn can hold the chat until this response resumes.
  it.each(["no continuation", "a 404", "a 409"])(
    "follows the session's streams and then reloads after %s",
    async (outcome) => {
      openPausedResponse([request]);
      if (outcome === "no continuation")
        postMock.mockResolvedValue({
          decision: "APPROVED",
          decided_via: "USER",
          continuation: null,
        });
      else
        postMock.mockRejectedValue(
          new ApiError({ status: outcome === "a 404" ? 404 : 409 }),
        );
      const view = render(<ToolApprovalCard approval={approval()} />);

      fireEvent.press(view.getByText("Approve once"));

      await waitFor(() => expect(recoverMock).toHaveBeenCalled());
      expect(recoverMock.mock.calls[0]?.slice(0, 2)).toEqual(["s", null]);
      expect(useChatSessionStore.getState().sessions.get("s")?.chatState).toBe(
        "settling",
      );
      expect(watchBackgroundAgents).not.toHaveBeenCalled();
    },
  );

  it("leaves the continuation to the chat when the user opens another one meanwhile", async () => {
    openPausedResponse([request]);
    useChatSessionStore.getState().hydrateSession("other", new Map());
    let respond: (
      value: Awaited<ReturnType<typeof postApprovalDecision>>,
    ) => void = () => {};
    postMock.mockReturnValue(
      new Promise((resolve) => {
        respond = resolve;
      }),
    );
    const view = render(<ToolApprovalCard approval={approval()} />);

    fireEvent.press(view.getByText("Approve once"));
    useChatSessionStore.getState().setCurrentSession("other");
    respond({
      approval_id: "a1",
      decision: "APPROVED",
      decided_via: "USER",
      continuation,
    });

    await waitFor(() =>
      expect(useToolApprovalUi.getState().localStatuses.get("a1")).toBe(
        "approved",
      ),
    );
    expect(recoverMock).not.toHaveBeenCalled();
    expect(watchBackgroundAgents).not.toHaveBeenCalled();
  });

  it("leaves the next stream to a reader that already runs", async () => {
    openPausedResponse([request]);
    useChatSessionStore
      .getState()
      .setAbortController("s", new AbortController());
    postMock.mockResolvedValue({
      decision: "APPROVED",
      decided_via: "USER",
      continuation,
    });
    const view = render(<ToolApprovalCard approval={approval()} />);

    fireEvent.press(view.getByText("Approve once"));

    await waitFor(() =>
      expect(useToolApprovalUi.getState().localStatuses.get("a1")).toBe(
        "approved",
      ),
    );
    expect(recoverMock).not.toHaveBeenCalled();
    // The reader follows it before it releases the chat.
    expect(
      useChatSessionStore.getState().sessions.get("s")?.queuedFollow,
    ).toEqual({ stream: continuation });
  });
});

describe("MessageRow approvals", () => {
  beforeEach(() => {
    useToolApprovalUi.setState({ localStatuses: new Map(), nudgeSeq: 0 });
  });

  function assistant(packets: Packet[]): Message {
    return {
      nodeId: 2,
      messageId: 2,
      parentNodeId: 1,
      type: "assistant",
      message: "",
      files: [],
      packets,
    };
  }

  const start: Packet = {
    placement: { turn_index: 0 },
    obj: {
      type: PacketType.CUSTOM_TOOL_START,
      tool_name: "lookup",
      display_name: "Lookup",
    },
  } as Packet;
  const requestPacket: Packet = { placement: { turn_index: 0 }, obj: request };

  it("shows the waiting card in the response", () => {
    const view = render(
      <MessageRow node={assistant([start, requestPacket])} agent={null} />,
    );
    expect(view.getByText("Approval requested: Lookup")).toBeTruthy();
  });

  it("shows the server outcome over the local decision", () => {
    useToolApprovalUi.setState({
      localStatuses: new Map([["a1", "approved"]]),
    });
    const view = render(
      <MessageRow
        node={assistant([
          start,
          requestPacket,
          {
            placement: { turn_index: 0 },
            obj: {
              type: PacketType.TOOL_APPROVAL_RESOLVED,
              approval_id: "a1",
              outcome: "rejected",
            },
          },
        ])}
        agent={null}
      />,
    );
    expect(view.getByText("Not approved: Lookup")).toBeTruthy();
  });
});
