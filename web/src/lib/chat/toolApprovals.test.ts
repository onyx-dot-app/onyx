import {
  Packet,
  PacketType,
  StopReason,
  ToolApprovalResolved,
} from "@/app/app/services/streamingModels";
import type { ApprovalDecisionResponse } from "@/lib/chat/types";
import type { Message } from "@/app/app/types";
import {
  asksUser,
  decidedStatus,
  readToolApprovals,
  readDockRequests,
  readWaitingToolRequests,
  stepRequestState,
  toolRequestId,
  useToolRequestUi,
} from "@/lib/chat/toolApprovals";
import {
  readToolQuestions,
  type ToolQuestionStatus,
} from "@/lib/chat/toolQuestions";
import type { ApprovalStatus } from "@/lib/approvals/types";

function request(approvalId: string, agentName: string | null = null): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_APPROVAL_REQUEST,
      approval_id: approvalId,
      tool_call_id: `call-${approvalId}`,
      tool_name: "mcp__3__github__create_issue",
      display_name: "Create issue",
      arguments: {},
      agent_name: agentName,
    },
  };
}

function resolved(
  approvalId: string,
  outcome: ToolApprovalResolved["outcome"]
): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_APPROVAL_RESOLVED,
      approval_id: approvalId,
      outcome,
    },
  };
}

function question(questionRequestId: string, turnIndex = 1): Packet {
  return {
    placement: { turn_index: turnIndex, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_QUESTION_REQUEST,
      question_request_id: questionRequestId,
      tool_call_id: `call-${questionRequestId}`,
      questions: [
        {
          id: "scope",
          header: "Scope",
          question: "Which files?",
          options: [
            { label: "All (Recommended)", description: "Every file." },
            { label: "Docs", description: "Only the docs." },
          ],
          multi_select: false,
        },
      ],
    },
  };
}

function answered(questionRequestId: string): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_QUESTION_RESOLVED,
      question_request_id: questionRequestId,
      outcome: "answered",
      answered_via: "card",
      answers: [
        {
          question_id: "scope",
          option_labels: ["Docs"],
          user_note: "and tests",
        },
      ],
      message: null,
    },
  };
}

function stopPacket(stopReason?: StopReason): Packet {
  return {
    placement: { turn_index: 9, tab_index: 0 },
    obj: { type: PacketType.STOP, stop_reason: stopReason },
  };
}

beforeEach(() =>
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  })
);

describe("readToolApprovals", () => {
  it("keeps the same read while appended packets cannot change it", () => {
    const packets = [request("a")];
    const first = readToolApprovals(packets);

    packets.push({
      placement: { turn_index: 2, tab_index: 0 },
      obj: { type: PacketType.MESSAGE_DELTA, content: "text" },
    });
    expect(readToolApprovals(packets)).toBe(first);

    packets.push(resolved("a", "approved"));
    expect(readToolApprovals(packets).entries[0]?.outcome).toBe("approved");
  });

  it("reads where the call of each request is placed", () => {
    const direct = {
      ...request("a"),
      placement: { turn_index: 1, tab_index: 2 },
    };
    const untabbed = { ...request("b"), placement: { turn_index: 3 } };
    const nested = {
      ...request("c"),
      placement: { turn_index: 4, tab_index: 0, sub_turn_index: 1 },
    };

    expect(
      readToolApprovals([direct, untabbed, nested]).entries.map(
        ({ turnIndex, tabIndex, subTurnIndex }) => ({
          turnIndex,
          tabIndex,
          subTurnIndex,
        })
      )
    ).toEqual([
      { turnIndex: 1, tabIndex: 2, subTurnIndex: null },
      { turnIndex: 3, tabIndex: 0, subTurnIndex: null },
      { turnIndex: 4, tabIndex: 0, subTurnIndex: 1 },
    ]);
  });

  it("reads a resolution that the replay and the live stream both send once", () => {
    const packets = [request("a"), resolved("a", "approved")];
    const replayed = readToolApprovals(packets).entries;

    packets.push(resolved("a", "approved"));
    expect(readToolApprovals(packets).entries).toEqual(replayed);
    expect(replayed).toHaveLength(1);
  });
});

describe("readToolQuestions", () => {
  it("keeps the same read until a question packet arrives", () => {
    const packets = [question("q")];
    const first = readToolQuestions(packets);

    packets.push(request("a"), stopPacket(StopReason.AWAITING_USER));
    expect(readToolQuestions(packets)).toBe(first);
    expect(first.entries[0]?.resolution).toBeNull();

    packets.push(answered("q"));
    expect(readToolQuestions(packets).entries[0]?.resolution).toMatchObject({
      outcome: "answered",
    });
  });
});

describe("asksUser", () => {
  it("finds approval requests and questions", () => {
    expect(asksUser([stopPacket()])).toBe(false);
    expect(asksUser([request("a")])).toBe(true);
    expect(asksUser([question("q")])).toBe(true);
  });
});

describe("readWaitingToolRequests", () => {
  function message(
    nodeId: number,
    type: Message["type"],
    packets: Packet[],
    parentNodeId: number | null,
    childNodeId: number | null = nodeId + 1
  ): Message {
    return {
      nodeId,
      messageId: nodeId,
      type,
      message: "",
      files: [],
      packets,
      toolCall: null,
      parentNodeId,
      latestChildNodeId: childNodeId,
      childrenNodeIds: childNodeId === null ? [] : [childNodeId],
    };
  }

  it("lists both kinds, oldest response first and by turn", () => {
    const tree = new Map(
      [
        message(1, "user", [], null),
        message(2, "assistant", [question("old", 3), answered("old")], 1),
        message(3, "user", [], 2),
        message(
          4,
          "assistant",
          [question("later", 4), request("first"), answered("other")],
          3,
          null
        ),
      ].map((item) => [item.nodeId, item])
    );

    expect(
      readWaitingToolRequests(tree).map((item) =>
        item.kind === "approval"
          ? item.request.approval_id
          : item.request.question_request_id
      )
    ).toEqual(["first", "later"]);
  });
});

describe("forgetStatuses", () => {
  it("drops local approval statuses and question answers by request ID", () => {
    const ui = useToolRequestUi.getState();
    ui.recordStatus("a", "approved");
    ui.recordAnswer("q", { kind: "closed" });
    ui.recordAnswer("other", { kind: "closed" });

    useToolRequestUi.getState().forgetStatuses(["a", "q"]);

    const state = useToolRequestUi.getState();
    expect([...state.localStatuses.keys()]).toEqual([]);
    expect([...state.localAnswers.keys()]).toEqual(["other"]);
  });
});

describe("stepRequestState", () => {
  function state(
    packets: Packet[],
    local = new Map<string, ApprovalStatus>(),
    answers = new Map<string, ToolQuestionStatus>()
  ) {
    return stepRequestState(packets, local, answers);
  }

  it.each([
    ["approved", null],
    ["approved_for_chat", null],
    ["rejected", { kind: "notRun", reason: "rejected" }],
    ["disabled", { kind: "notRun", reason: "disabled" }],
    ["cancelled", { kind: "notRun", reason: "cancelled" }],
  ] as const)("shows the %s outcome as %j", (outcome, expected) => {
    expect(state([request("a"), resolved("a", outcome)])).toEqual(expected);
  });

  it("ends the wait with a local decision, before its resolution arrives", () => {
    expect(state([request("a")])).toEqual({
      kind: "waiting",
      awaits: "approval",
    });
    expect(state([request("a")], new Map([["a", "approved"]]))).toBeNull();
    expect(state([request("a")], new Map([["a", "rejected"]]))).toEqual({
      kind: "notRun",
      reason: "rejected",
    });
  });

  it("ignores a resolution without a known outcome", () => {
    const unknown = {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_APPROVAL_RESOLVED,
        approval_id: "a",
        outcome: "deferred",
      },
    } as unknown as Packet;

    expect(state([request("a"), unknown])).toEqual({
      kind: "waiting",
      awaits: "approval",
    });
  });

  it.each([
    ["a server stop for another reason", StopReason.FINISHED],
    ["the approval wait's stop", StopReason.AWAITING_USER],
    ["a stop this client added", undefined],
  ])(
    "keeps a request waiting after %s until its outcome arrives",
    (_, stopReason) => {
      const packets = [request("a"), stopPacket(stopReason)];
      expect(state(packets)).toEqual({ kind: "waiting", awaits: "approval" });
      expect(state([...packets, resolved("a", "cancelled")])).toEqual({
        kind: "notRun",
        reason: "cancelled",
      });
    }
  );

  it("shows a background agent's request waiting, but not as a call that did not run", () => {
    expect(state([request("a", "Researcher")])).toEqual({
      kind: "waiting",
      awaits: "approval",
    });
    expect(
      state([request("a", "Researcher"), resolved("a", "rejected")])
    ).toBeNull();
  });

  it("waits for an answer until this client answers or the resolution arrives", () => {
    expect(state([question("q")])).toEqual({
      kind: "waiting",
      awaits: "answer",
    });
    expect(
      state([question("q")], undefined, new Map([["q", { kind: "closed" }]]))
    ).toBeNull();
    expect(state([question("q"), answered("q")])).toBeNull();
  });
});

describe("readDockRequests", () => {
  function message(
    nodeId: number,
    type: Message["type"],
    packets: Packet[],
    parentNodeId: number | null,
    childNodeId: number | null = nodeId + 1
  ): Message {
    return {
      nodeId,
      messageId: nodeId,
      type,
      message: "",
      files: [],
      packets,
      toolCall: null,
      parentNodeId,
      latestChildNodeId: childNodeId,
      childrenNodeIds: childNodeId === null ? [] : [childNodeId],
    };
  }

  const tree = new Map(
    [
      message(1, "user", [], null),
      message(2, "assistant", [request("older"), question("q", 2)], 1),
      message(3, "user", [], 2),
      message(4, "assistant", [request("newest", "Researcher")], 3, null),
    ].map((item) => [item.nodeId, item])
  );

  it("lists every waiting request newest first", () => {
    expect(
      readDockRequests(tree, new Map(), new Map()).map(toolRequestId)
    ).toEqual(["newest", "q", "older"]);
  });

  it("leaves out the requests that this client decided or answered", () => {
    expect(
      readDockRequests(
        tree,
        new Map([["newest", "approved"]]),
        new Map([["q", { kind: "answered", answers: null, message: "Docs" }]])
      ).map(toolRequestId)
    ).toEqual(["older"]);
  });
});

describe("decidedStatus", () => {
  it.each([
    ["APPROVED", "USER", "approved"],
    ["APPROVED", "SESSION_GRANT", "approvedForSession"],
    ["REJECTED", "USER", "rejected"],
    ["REJECTED", "POLICY", "disabled"],
  ] as const)("shows %s via %s as %s", (decision, decidedVia, status) => {
    const response: ApprovalDecisionResponse = {
      approval_id: "a",
      decision,
      decided_via: decidedVia,
      continuation: null,
    };
    expect(decidedStatus(response)).toBe(status);
  });
});

describe("nudgeRequest", () => {
  afterEach(() => jest.useRealTimers());

  it("drops a nudge that no card handled", () => {
    jest.useFakeTimers();
    useToolRequestUi.getState().nudgeRequest("a");
    expect(useToolRequestUi.getState().nudge?.requestId).toBe("a");

    jest.advanceTimersByTime(2000);

    expect(useToolRequestUi.getState().nudge).toBeNull();
  });
});
