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
  localDecision,
  NO_LOCAL_DECISIONS,
  readToolApprovals,
  readToolRequests,
  readWaitingToolRequests,
  stepRequestState,
  toolRequestState,
  useToolRequestUi,
} from "@/lib/chat/toolApprovals";
import {
  readToolQuestions,
  type ToolQuestionStatus,
} from "@/lib/chat/toolQuestions";

function request(approvalId: string, agentName: string | null = null): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_APPROVAL_REQUEST,
      approval_id: approvalId,
      tool_call_id: `call-${approvalId}`,
      tool_name: "mcp__github__create_issue",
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
      agent_name: null,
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

function browserSwitchOffer(questionRequestId: string): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_QUESTION_REQUEST,
      agent_name: null,
      question_request_id: questionRequestId,
      tool_call_id: `call-${questionRequestId}`,
      questions: [
        {
          id: "browser_switch",
          header: "Browser",
          question: "The page needs your signed-in session.",
          options: [
            { label: "Switch", description: "" },
            { label: "Not now", description: "" },
          ],
          multi_select: false,
          browser_switch: "chrome",
        },
      ],
    },
  };
}

function connectOffer(questionRequestId: string): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_QUESTION_REQUEST,
      agent_name: null,
      question_request_id: questionRequestId,
      tool_call_id: `call-${questionRequestId}`,
      questions: [
        {
          id: "connect",
          header: "Connect",
          question: "Connect Linear?",
          options: [
            { label: "Connect", description: "" },
            { label: "Not now", description: "" },
          ],
          multi_select: false,
          connect: {
            integration_id: 4,
            proactive: false,
            name: "Linear",
            needs_admin: false,
            scopes: [],
          },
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
      readWaitingToolRequests(tree, NO_LOCAL_DECISIONS).map((item) => item.id)
    ).toEqual(["first", "later"]);
  });

  it("drops a card that a later response's offer of its app ended", () => {
    const tree = new Map(
      [
        message(1, "user", [], null),
        message(2, "assistant", [connectOffer("older")], 1),
        message(3, "user", [], 2),
        message(
          4,
          "assistant",
          [
            {
              placement: { turn_index: 1, tab_index: 0 },
              obj: {
                type: PacketType.TOOL_QUESTION_RESOLVED,
                question_request_id: "older",
                outcome: "cancelled",
              },
            },
            connectOffer("newer"),
          ],
          3,
          null
        ),
      ].map((item) => [item.nodeId, item])
    );
    expect(
      readWaitingToolRequests(tree, NO_LOCAL_DECISIONS).map((item) => item.id)
    ).toEqual(["newer"]);
  });

  it("lists an open offer to connect an app as an offer", () => {
    const tree = new Map(
      [
        message(1, "user", [], null),
        message(2, "assistant", [connectOffer("c")], 1, null),
      ].map((item) => [item.nodeId, item])
    );
    expect(
      readWaitingToolRequests(tree, NO_LOCAL_DECISIONS).map((item) => [
        item.id,
        item.kind,
      ])
    ).toEqual([["c", "offer"]]);
    expect(
      readWaitingToolRequests(tree, {
        localStatuses: new Map(),
        localAnswers: new Map([
          ["c", { kind: "answered", answers: null, message: null }],
        ]),
      })
    ).toEqual([]);
  });

  it("lists an open browser switch offer as an offer", () => {
    const tree = new Map(
      [
        message(1, "user", [], null),
        message(2, "assistant", [browserSwitchOffer("b")], 1, null),
      ].map((item) => [item.nodeId, item])
    );
    expect(
      readWaitingToolRequests(tree, NO_LOCAL_DECISIONS).map((item) => [
        item.id,
        item.kind,
      ])
    ).toEqual([["b", "offer"]]);
  });

  it("retires a browser switch when the next turn starts", () => {
    const tree = new Map(
      [
        message(1, "user", [], null),
        message(2, "assistant", [browserSwitchOffer("b")], 1, 3),
        message(3, "user", [], 2, 4),
        message(4, "assistant", [], 3, null),
      ].map((item) => [item.nodeId, item])
    );
    expect(readWaitingToolRequests(tree, NO_LOCAL_DECISIONS)).toEqual([]);
  });

  it("leaves out the requests that this client decided or answered", () => {
    const tree = new Map(
      [
        message(1, "user", [], null),
        message(
          2,
          "assistant",
          [request("first"), request("agent", "Researcher"), question("q", 2)],
          1,
          null
        ),
      ].map((item) => [item.nodeId, item])
    );

    expect(
      readWaitingToolRequests(tree, {
        localStatuses: new Map([["first", "approved"]]),
        localAnswers: new Map([["q", { kind: "closed" }]]),
      }).map((item) => [item.id, item.agentName])
    ).toEqual([["agent", "Researcher"]]);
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

describe("toolRequestState", () => {
  const [approval] = readToolRequests([request("a")]);
  const [asked] = readToolRequests([question("q")]);

  it.each([
    ["approved", { kind: "ended", notRun: null }],
    ["approved_for_chat", { kind: "ended", notRun: null }],
    ["rejected", { kind: "ended", notRun: "rejected" }],
    ["disabled", { kind: "ended", notRun: "disabled" }],
    ["cancelled", { kind: "ended", notRun: "cancelled" }],
  ] as const)("reads the %s outcome as %j", (outcome, expected) => {
    const [entry] = readToolRequests([request("a"), resolved("a", outcome)]);
    expect(toolRequestState(entry!, "approved")).toEqual(expected);
  });

  it("waits until this client decides, then until the resolution arrives", () => {
    expect(toolRequestState(approval!, undefined)).toEqual({ kind: "waiting" });
    expect(toolRequestState(approval!, "approved")).toEqual({
      kind: "decided",
    });
    expect(toolRequestState(approval!, "rejected")).toEqual({
      kind: "ended",
      notRun: "rejected",
    });
    expect(toolRequestState(asked!, undefined)).toEqual({ kind: "waiting" });
    expect(toolRequestState(asked!, { kind: "closed" })).toEqual({
      kind: "decided",
    });
    const [answered_] = readToolRequests([question("q"), answered("q")]);
    expect(toolRequestState(answered_!, undefined)).toEqual({
      kind: "ended",
      notRun: null,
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
    const [entry] = readToolRequests([request("a"), unknown]);
    expect(toolRequestState(entry!, undefined)).toEqual({ kind: "waiting" });
  });

  it.each([
    ["a server stop for another reason", StopReason.FINISHED],
    ["the approval wait's stop", StopReason.AWAITING_USER],
    ["a stop this client added", undefined],
  ])(
    "keeps a request waiting after %s until its outcome arrives",
    (_, stopReason) => {
      const [entry] = readToolRequests([request("a"), stopPacket(stopReason)]);
      expect(toolRequestState(entry!, undefined)).toEqual({ kind: "waiting" });
    }
  );
});

describe("stepRequestState", () => {
  function stepState(packets: Packet[], local = NO_LOCAL_DECISIONS) {
    const entries = readToolRequests(packets);
    return stepRequestState(
      entries,
      new Map(
        entries.map((entry) => [
          entry.id,
          toolRequestState(entry, localDecision(local, entry)),
        ])
      )
    );
  }

  it("says what the call waits for, then how the user decided", () => {
    expect(stepState([request("a")])).toEqual({
      kind: "approval",
      requestIds: ["a"],
      state: "waiting",
    });
    expect(stepState([question("q")])).toEqual({
      kind: "waiting",
      awaits: "answer",
    });
    expect(stepState([request("a"), resolved("a", "rejected")])).toEqual({
      kind: "approval",
      requestIds: ["a"],
      state: "rejected",
    });
    expect(stepState([request("a"), resolved("a", "approved")])).toEqual({
      kind: "approval",
      requestIds: ["a"],
      state: "approved",
    });
    expect(
      stepState([request("a")], {
        localStatuses: new Map([["a", "approved"]]),
        localAnswers: new Map(),
      })
    ).toEqual({ kind: "approval", requestIds: ["a"], state: "approved" });
    expect(stepState([request("a"), resolved("a", "disabled")])).toEqual({
      kind: "notRun",
      reason: "disabled",
    });
  });

  it("lets an offer to connect an app wait only in the dock", () => {
    expect(stepState([connectOffer("c")])).toBeNull();
    expect(stepState([connectOffer("c"), question("q")])).toEqual({
      kind: "waiting",
      awaits: "answer",
    });
  });

  it("names every waiting approval request of the step", () => {
    expect(stepState([request("a"), request("b")])).toEqual({
      kind: "approval",
      requestIds: ["a", "b"],
      state: "waiting",
    });
  });

  it("keeps a command running when one of its app requests does not pass", () => {
    const appRequest = (approvalId: string): Packet => {
      const packet = request(approvalId);
      return {
        ...packet,
        obj: { ...packet.obj, expires_at: "2026-12-11T00:00:00Z" },
      } as Packet;
    };
    expect(stepState([appRequest("a")])).toEqual({
      kind: "approval",
      requestIds: ["a"],
      state: "waiting",
    });
    expect(stepState([appRequest("a"), resolved("a", "rejected")])).toBeNull();
    expect(stepState([appRequest("a"), resolved("a", "disabled")])).toBeNull();
    expect(stepState([appRequest("a"), resolved("a", "approved")])).toBeNull();
    expect(
      stepState([appRequest("a")], {
        localStatuses: new Map([["a", "rejected"]]),
        localAnswers: new Map(),
      })
    ).toBeNull();
  });

  it("leaves a background agent's request off the call that started the agent", () => {
    expect(stepState([request("a", "Researcher")])).toBeNull();
    expect(
      stepState([request("a", "Researcher"), resolved("a", "rejected")])
    ).toBeNull();
  });
});

describe("decidedStatus", () => {
  it.each([
    ["APPROVED", "USER", "approved"],
    ["APPROVED", "SESSION_GRANT", "approved"],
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
