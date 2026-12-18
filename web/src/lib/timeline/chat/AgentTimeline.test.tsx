import { act, render, screen, within } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import {
  MemoryCommand,
  Packet,
  PacketType,
  StopReason,
} from "@/app/app/services/streamingModels";
import type { MinimalAgent } from "@/lib/agents/types";
import { findRunStepRow } from "@/lib/timeline/components/RunStep";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  AgentTimeline,
  MAX_HOISTED_STEPS,
} from "@/lib/timeline/chat/AgentTimeline";
import type {
  TransformedStep,
  TurnGroup,
} from "@/lib/timeline/chat/transformers";

const agent: MinimalAgent = {
  id: 0,
  name: "Default Chat",
  description: "",
  tools: [],
  starter_messages: null,
  document_sets: [],
  is_public: true,
  is_listed: true,
  display_priority: null,
  is_featured: false,
  builtin_persona: true,
  owner: null,
  owner_group: null,
  user_permission: "VIEWER",
};

function step(tabIndex: number): TransformedStep {
  const packets: Packet[] = [
    {
      placement: { turn_index: 0, tab_index: tabIndex },
      obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: true },
    },
  ];
  return {
    key: `0-${tabIndex}`,
    groupKey: `0-${tabIndex}`,
    turnIndex: 0,
    tabIndex,
    packets,
    nestedCalls: [],
    streamPackets: packets,
    codeMode: null,
  };
}

// Parallel calls render as one step each, in order.
const parallelTurn: TurnGroup[] = [
  { turnIndex: 0, steps: [step(0)] },
  { turnIndex: 0, steps: [step(1)] },
];
const noTurns: TurnGroup[] = [];
const sequentialTurn: TurnGroup[] = [{ turnIndex: 0, steps: [step(0)] }];

/** The run card's own header: the collapsible header outside every step. */
function cardHeader() {
  const header = Array.from(
    document.querySelectorAll<HTMLElement>(".opal-collapsible-header")
  ).find((element) => element.closest("[data-run-step-id]") === null);
  expect(header).toBeDefined();
  return within(header!);
}

/** The command's step row, hoisted or inside the run card. */
function commandStep() {
  const row = findRunStepRow(document.body, "command:0");
  expect(row).not.toBeNull();
  return within(row!);
}

beforeEach(() => {
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: "s" });
  useChatSessionStore.getState().createSession("s");
});

const command: Packet[] = [
  {
    placement: { turn_index: MAX_HOISTED_STEPS, tab_index: 0 },
    obj: {
      type: PacketType.EXEC_COMMAND_START,
      cmd: "npm test",
      workdir: null,
    },
  },
  {
    placement: { turn_index: MAX_HOISTED_STEPS, tab_index: 0 },
    obj: { type: PacketType.EXEC_OUTPUT_DELTA, text: "all tests passed" },
  },
];
// More steps than a hoisted run has, so they collapse into one run card.
const longRun: TurnGroup[] = [
  ...Array.from({ length: MAX_HOISTED_STEPS }, (_, index) => ({
    turnIndex: index,
    steps: [step(index)],
  })),
  {
    turnIndex: MAX_HOISTED_STEPS,
    steps: [
      {
        key: "command",
        groupKey: "command",
        turnIndex: MAX_HOISTED_STEPS,
        tabIndex: 0,
        packets: command,
        nestedCalls: [],
        streamPackets: command,
        codeMode: null,
      },
    ],
  },
];

describe("AgentTimeline's handover to the run card", () => {
  it("keeps an open step open inside the open run card", async () => {
    const user = userEvent.setup();
    const commandOnly = longRun.slice(-1);
    const view = render(
      <AgentTimeline turnGroups={commandOnly} chatState={{ agent }} />
    );

    await user.click(
      screen.getByRole("button", { name: /^(Expand|Fold) Running npm/ })
    );
    expect(await screen.findByText("all tests passed")).toBeVisible();

    await act(async () =>
      view.rerender(
        <AgentTimeline turnGroups={longRun} chatState={{ agent }} />
      )
    );

    // The card's title names the running step, so both buttons share a name.
    expect(
      cardHeader().getByRole("button", { name: /Running npm/, expanded: true })
    ).toBeInTheDocument();
    expect(screen.getByText("all tests passed")).toBeVisible();
    expect(
      commandStep().getByRole("button", { name: /Running npm/ })
    ).toHaveFocus();
  });

  it("moves the focus to the same step inside the run card", async () => {
    const user = userEvent.setup();
    const commandOnly = longRun.slice(-1);
    const view = render(
      <AgentTimeline turnGroups={commandOnly} chatState={{ agent }} />
    );

    await user.click(
      screen.getByRole("button", { name: /^(Expand|Fold) Running npm/ })
    );
    expect(
      screen.getByRole("button", { name: /^(Expand|Fold) Running npm/ })
    ).toHaveFocus();

    await act(async () =>
      view.rerender(
        <AgentTimeline turnGroups={longRun} chatState={{ agent }} />
      )
    );

    expect(
      commandStep().getByRole("button", { name: /^Fold Running npm/ })
    ).toHaveFocus();
  });
});

describe("AgentTimeline's collapsed run card", () => {
  it("titles a working run by its current step", () => {
    render(<AgentTimeline turnGroups={longRun} chatState={{ agent }} />);

    expect(cardHeader().getByText("Running npm...")).toBeVisible();
  });

  it("says what a finished run did and how long it worked", () => {
    render(
      <AgentTimeline
        turnGroups={longRun}
        chatState={{ agent }}
        stopPacketSeen
        processingDurationSeconds={12}
      />
    );

    expect(screen.getByText(/^12s$/)).toBeVisible();
    expect(screen.getByText("Searched the web, ran a command")).toBeVisible();
  });

  // A query step that read `table`, as its own turn.
  function queryTurn(turnIndex: number, table: string): TurnGroup {
    const placement = { turn_index: turnIndex, tab_index: 0 };
    const packets: Packet[] = [
      {
        placement,
        obj: { type: PacketType.POSTGRES_TOOL_START, query: { table } },
      },
      {
        placement,
        obj: { type: PacketType.POSTGRES_TOOL_DOCUMENTS, documents: [] },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ];
    return {
      turnIndex,
      steps: [
        {
          key: `query-${turnIndex}`,
          groupKey: `query-${turnIndex}`,
          turnIndex,
          tabIndex: 0,
          packets,
          nestedCalls: [],
          streamPackets: packets,
          codeMode: null,
        },
      ],
    };
  }

  it("names the query tool when a run only queried", () => {
    // Knowledge-base and chat-history queries are the same tool.
    const queries = Array.from({ length: MAX_HOISTED_STEPS + 1 }, (_, i) =>
      queryTurn(i, i % 2 === 0 ? "document" : "chat_message")
    );
    render(
      <AgentTimeline
        turnGroups={queries}
        chatState={{ agent }}
        stopPacketSeen
      />
    );

    expect(screen.getByText("Queried the knowledge base")).toBeVisible();
  });

  it("counts queries as commands among other kinds", () => {
    // Web searches, a command, then two queries.
    const mixed = [
      ...longRun,
      queryTurn(MAX_HOISTED_STEPS + 1, "document"),
      queryTurn(MAX_HOISTED_STEPS + 2, "chat_message"),
    ];
    render(
      <AgentTimeline turnGroups={mixed} chatState={{ agent }} stopPacketSeen />
    );

    expect(screen.getByText("Searched the web, ran 3 commands")).toBeVisible();
  });

  it("counts grouped same-table queries by call count in the run summary", () => {
    // Web searches, a command, then two consecutive document queries that group into one row.
    const mixed = [
      ...longRun,
      queryTurn(MAX_HOISTED_STEPS + 1, "document"),
      queryTurn(MAX_HOISTED_STEPS + 2, "document"),
    ];
    render(
      <AgentTimeline turnGroups={mixed} chatState={{ agent }} stopPacketSeen />
    );

    expect(screen.getByText("Searched the web, ran 3 commands")).toBeVisible();
  });

  it("excludes failed calls inside a grouped query step from the run summary count", () => {
    const failedTurnIndex = MAX_HOISTED_STEPS + 2;
    const failedPlacement = { turn_index: failedTurnIndex, tab_index: 0 };
    const failedPackets: Packet[] = [
      {
        placement: failedPlacement,
        obj: {
          type: PacketType.POSTGRES_TOOL_START,
          query: { table: "document" },
        },
      },
      {
        placement: failedPlacement,
        obj: {
          type: PacketType.POSTGRES_TOOL_DOCUMENTS,
          documents: [],
          error: "query timed out",
        },
      },
      { placement: failedPlacement, obj: { type: PacketType.SECTION_END } },
    ];
    const failedQueryTurn: TurnGroup = {
      turnIndex: failedTurnIndex,
      steps: [
        {
          key: `query-${failedTurnIndex}`,
          groupKey: `query-${failedTurnIndex}`,
          turnIndex: failedTurnIndex,
          tabIndex: 0,
          packets: failedPackets,
          nestedCalls: [],
          streamPackets: failedPackets,
          codeMode: null,
        },
      ],
    };
    const mixed = [
      ...longRun,
      queryTurn(MAX_HOISTED_STEPS + 1, "document"),
      failedQueryTurn,
    ];
    render(
      <AgentTimeline turnGroups={mixed} chatState={{ agent }} stopPacketSeen />
    );

    // 1 shell command + 1 succeeded document query (the failed query is excluded).
    expect(screen.getByText("Searched the web, ran 2 commands")).toBeVisible();
  });

  // A memory step of `command`, as its own turn.
  function memoryTurn(
    turnIndex: number,
    command: MemoryCommand,
    changed?: boolean
  ): TurnGroup {
    const placement = { turn_index: turnIndex, tab_index: 0 };
    const packets: Packet[] = [
      {
        placement,
        obj: { type: PacketType.MEMORY_TOOL_START, command, path: null },
      },
      {
        placement,
        obj: {
          type: PacketType.MEMORY_TOOL_DELTA,
          command,
          path: null,
          changed,
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ];
    return {
      turnIndex,
      steps: [
        {
          key: `memory-${turnIndex}`,
          groupKey: `memory-${turnIndex}`,
          turnIndex,
          tabIndex: 0,
          packets,
          nestedCalls: [],
          streamPackets: packets,
          codeMode: null,
        },
      ],
    };
  }

  it("says a run that only read memory checked it", () => {
    const reads: MemoryCommand[] = ["list", "read", "view"];
    const turns = Array.from({ length: MAX_HOISTED_STEPS + 1 }, (_, i) =>
      memoryTurn(i, reads[i % reads.length]!)
    );
    render(
      <AgentTimeline turnGroups={turns} chatState={{ agent }} stopPacketSeen />
    );

    expect(cardHeader().getByText("Checked memory")).toBeVisible();
  });

  it("says a run that read and changed memory updated it", () => {
    const turns = [
      ...Array.from({ length: MAX_HOISTED_STEPS }, (_, i) =>
        memoryTurn(i, "read")
      ),
      memoryTurn(MAX_HOISTED_STEPS, "str_replace"),
    ];
    render(
      <AgentTimeline turnGroups={turns} chatState={{ agent }} stopPacketSeen />
    );

    // The title, and the last step's status beside it.
    expect(cardHeader().getAllByText("Updated memory")[0]).toBeVisible();
    expect(cardHeader().queryByText(/checked memory/i)).toBeNull();
  });

  it("says a run whose memory call changed nothing checked memory", () => {
    // A bio call that found the fact already saved reports no change.
    const turns = Array.from({ length: MAX_HOISTED_STEPS + 1 }, (_, i) =>
      memoryTurn(i, "remember", false)
    );
    render(
      <AgentTimeline turnGroups={turns} chatState={{ agent }} stopPacketSeen />
    );

    expect(cardHeader().getAllByText("Checked memory")[0]).toBeVisible();
    expect(cardHeader().queryByText(/updated memory/i)).toBeNull();
  });

  it("says a run that only read past chats searched them", () => {
    const commands: MemoryCommand[] = [
      "search_personal_context",
      "search_past_chats",
      "recent_chats",
      "read_chat",
    ];
    const turns = Array.from({ length: MAX_HOISTED_STEPS + 1 }, (_, i) =>
      // Past-chat calls report no memory change.
      memoryTurn(i, commands[i % commands.length]!, false)
    );
    render(
      <AgentTimeline turnGroups={turns} chatState={{ agent }} stopPacketSeen />
    );

    expect(cardHeader().getByText("Searched past chats")).toBeVisible();
    expect(cardHeader().queryByText(/memory/i)).toBeNull();
  });

  it("leaves a poll of a running command out of the summary", () => {
    const turnIndex = MAX_HOISTED_STEPS + 1;
    const poll: Packet[] = [
      {
        placement: { turn_index: turnIndex, tab_index: 0 },
        obj: { type: PacketType.WRITE_STDIN_START, session_id: "7", chars: "" },
      },
    ];
    render(
      <AgentTimeline
        turnGroups={[
          ...longRun,
          {
            turnIndex,
            steps: [
              {
                key: "poll",
                groupKey: "poll",
                turnIndex,
                tabIndex: 0,
                packets: poll,
                nestedCalls: [],
                streamPackets: poll,
                codeMode: null,
              },
            ],
          },
        ]}
        chatState={{ agent }}
        stopPacketSeen
        processingDurationSeconds={12}
      />
    );

    expect(screen.getByText("Searched the web, ran a command")).toBeVisible();
  });

  it("leaves a failed step and a skill list out of the summary", () => {
    const failedTurn = MAX_HOISTED_STEPS + 1;
    const listTurn = MAX_HOISTED_STEPS + 2;
    const failedPatch: Packet[] = [
      {
        placement: { turn_index: failedTurn, tab_index: 0 },
        obj: {
          type: PacketType.APPLY_PATCH_START,
          patch: "*** Begin Patch",
          tool_name: "apply_patch",
        },
      },
      {
        placement: { turn_index: failedTurn, tab_index: 0 },
        obj: { type: PacketType.ERROR, message: "patch failed" },
      },
    ];
    const skillList: Packet[] = [
      {
        placement: { turn_index: listTurn, tab_index: 0 },
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "skills_list",
          display_name: "List skills",
        },
      },
      {
        placement: { turn_index: listTurn, tab_index: 0 },
        obj: { type: PacketType.SECTION_END },
      },
    ];
    const extra = (key: string, turnIndex: number, packets: Packet[]) => ({
      turnIndex,
      steps: [
        {
          key,
          groupKey: key,
          turnIndex,
          tabIndex: 0,
          packets,
          nestedCalls: [],
          streamPackets: packets,
          codeMode: null,
        },
      ],
    });
    render(
      <AgentTimeline
        turnGroups={[
          ...longRun,
          extra("patch", failedTurn, failedPatch),
          extra("skills", listTurn, skillList),
        ]}
        chatState={{ agent }}
        stopPacketSeen
        processingDurationSeconds={12}
      />
    );

    expect(screen.getByText("Searched the web, ran a command")).toBeVisible();
  });

  it("titles a stopped run as a finished one", () => {
    render(
      <AgentTimeline
        turnGroups={longRun}
        chatState={{ agent }}
        stopPacketSeen
        stopReason={StopReason.USER_CANCELLED}
        processingDurationSeconds={12}
      />
    );

    expect(screen.getByText(/^12s$/)).toBeVisible();
    expect(screen.queryByText(/stopped/i)).not.toBeInTheDocument();
  });

  it("does not time a later run by the response's start", () => {
    render(
      <AgentTimeline
        turnGroups={longRun}
        chatState={{ agent }}
        stopPacketSeen
        processingDurationSeconds={12}
        isFirstRun={false}
      />
    );

    expect(screen.getByText("Searched the web, ran a command")).toBeVisible();
    expect(screen.queryByText(/^12s$/)).not.toBeInTheDocument();
  });

  it("times a later run from its first step", async () => {
    let now = 1_000_000;
    const clock = jest.spyOn(Date, "now").mockImplementation(() => now);
    try {
      const view = render(
        <AgentTimeline
          turnGroups={longRun.slice(0, 1)}
          chatState={{ agent }}
          isFirstRun={false}
        />
      );
      now += 40_000;
      view.rerender(
        <AgentTimeline
          turnGroups={longRun}
          chatState={{ agent }}
          isFirstRun={false}
        />
      );
      view.rerender(
        <AgentTimeline
          turnGroups={longRun}
          chatState={{ agent }}
          isFirstRun={false}
          stopPacketSeen
        />
      );

      expect(await screen.findByText(/^40s$/)).toBeVisible();
    } finally {
      clock.mockRestore();
    }
  });

  it("keeps a later run's time when it collapses as it stops", async () => {
    let now = 1_000_000;
    const clock = jest.spyOn(Date, "now").mockImplementation(() => now);
    try {
      const view = render(
        <AgentTimeline
          turnGroups={longRun.slice(0, 1)}
          chatState={{ agent }}
          isFirstRun={false}
        />
      );
      now += 40_000;
      // The sixth step and the stop arrive together: the run card first
      // mounts settled.
      view.rerender(
        <AgentTimeline
          turnGroups={longRun}
          chatState={{ agent }}
          isFirstRun={false}
          stopPacketSeen
        />
      );

      expect(await screen.findByText(/^40s$/)).toBeVisible();
    } finally {
      clock.mockRestore();
    }
  });
});

describe("AgentTimeline while a tool call waits for the user", () => {
  it.each([
    [
      "parallel tool calls",
      parallelTurn,
      false,
      "approval",
      "Waiting for your approval...",
    ],
    [
      "a preamble",
      sequentialTurn,
      true,
      "approval",
      "Waiting for your approval...",
    ],
    [
      "a preamble and a question",
      sequentialTurn,
      true,
      "answer",
      "Waiting for your answer...",
    ],
    [
      "a preamble and only a question",
      noTurns,
      true,
      "answer",
      "Waiting for your answer...",
    ],
    [
      "tool calls in a chat that the viewer only reads",
      parallelTurn,
      false,
      "ownerApproval",
      "Waiting for the owner's approval...",
    ],
    [
      "a question in a chat that the viewer only reads",
      noTurns,
      true,
      "ownerAnswer",
      "Waiting for the owner's answer...",
    ],
  ] as const)(
    "names the wait after %s",
    (_, turnGroups, hasDisplayContent, awaitingUser, label) => {
      render(
        <AgentTimeline
          turnGroups={turnGroups}
          chatState={{ agent }}
          hasDisplayContent={hasDisplayContent}
          awaitingUser={awaitingUser}
        />
      );

      expect(screen.getByText(label)).toBeVisible();
    }
  );

  it("insets the waiting run card once inside the hoisted step cards", () => {
    render(
      <AgentTimeline
        turnGroups={parallelTurn}
        chatState={{ agent }}
        hasDisplayContent={false}
        awaitingUser="approval"
      />
    );

    const insets = document.querySelectorAll(
      ".px-\\(--timeline-agent-message-padding-left\\)"
    );
    const label = screen.getByText("Waiting for your approval...");
    expect(
      Array.from(insets).filter((inset) => inset.contains(label))
    ).toHaveLength(1);
  });
});
