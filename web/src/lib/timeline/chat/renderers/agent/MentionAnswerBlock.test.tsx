import { act, render, screen, within } from "@tests/setup/test-utils";
import type { Message } from "@/app/app/types";
import {
  type Packet,
  PacketType,
  StopReason,
} from "@/app/app/services/streamingModels";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import { groupCitations } from "@/lib/timeline/chat/renderers/agent/MentionAnswerBlock";
import type { GroupedPacket } from "@/lib/timeline/chat/hooks/packetProcessor";
import type { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { mentionCall } from "@tests/setup/agentTestUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { LlmManager } from "@/lib/hooks";

jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    resetTTS: jest.fn(),
    streamTTS: jest.fn(),
    stopTTS: jest.fn(),
    activeMessageNodeId: null,
    isAwaitingAutoPlaybackStart: false,
  }),
}));

const chatState: FullChatState = { agent: { id: 3, name: "Planner" } };

const BUDGET = { type: "agent", persona_id: 7, name: "Budget" } as const;
const TRAVEL = { type: "agent", persona_id: 8, name: "Travel" } as const;

function ownText(text: string, turn = 1): Packet[] {
  const at = { turn_index: turn, tab_index: 0 };
  return [
    {
      placement: at,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "own",
        content: "",
        final_documents: null,
      },
    },
    { placement: at, obj: { type: PacketType.MESSAGE_DELTA, content: text } },
    { placement: at, obj: { type: PacketType.SECTION_END } },
  ];
}

const QUIET_END: Packet = {
  placement: { turn_index: 0 },
  obj: { type: PacketType.QUIET_END },
};

const FOLLOW_UP: Packet = {
  placement: { turn_index: 1, tab_index: 0 },
  obj: {
    type: PacketType.USER_MESSAGE,
    id: "follow-up",
    message: "Thanks.",
    mentions: [],
  },
};

const STOP: Packet = {
  placement: { turn_index: 2, tab_index: 0 },
  obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
};

function question(mentions: Message["mentions"]): Message {
  return {
    nodeId: 1,
    parentNodeId: null,
    type: "user",
    message: "@Budget @Travel plan it",
    files: [],
    toolCall: null,
    packets: [],
    mentions,
  };
}

async function renderAnswer(
  packets: Packet[],
  mentions: Message["mentions"],
  hideFooter = true
) {
  render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      restoredPacketCount={packets.length}
      chatState={chatState}
      nodeId={2}
      messageId={12}
      parentMessage={question(mentions)}
      llmManager={null}
      hideFooter={hideFooter}
      disableTTS
    />
  );
  // The agents list loads after the first render.
  await act(async () => {});
}

let fetchMock: jest.SpyInstance;

beforeEach(() => {
  // The viewer can load none of the named agents, as in a shared chat.
  fetchMock = mockFetch({
    [SWR_KEYS.agents]: [],
    [SWR_KEYS.tools]: [],
    [SWR_KEYS.integrations]: [],
  });
});

afterEach(() => fetchMock.mockRestore());

function blocks() {
  return screen.getAllByTestId("mention-answer");
}

/** The names on the answer labels, in page order, without the avatars. */
function labelNames(root: HTMLElement = document.body) {
  return within(root)
    .getAllByTestId("answer-agent")
    .map((label) => label.querySelector("p")?.textContent);
}

test("a named agent's answer shows in full under its recorded name, not as a step", async () => {
  await renderAnswer(
    [...mentionCall(0, 7, "Spend at most 500 dollars."), STOP],
    [BUDGET]
  );
  const [block] = blocks();
  expect(labelNames(block)).toEqual(["Budget"]);
  expect(block).toHaveTextContent("Spend at most 500 dollars.");
  expect(screen.queryByText("Ask agent")).not.toBeInTheDocument();
  // With no own text, the chat's agent shows no empty answer of its own.
  expect(screen.getAllByTestId("answer-agent")).toHaveLength(1);
  // The turn hides its footer, so the answer shows no toolbar either.
  expect(screen.queryByTestId("mention-answer-footer")).not.toBeInTheDocument();
});

test("several agents answer in the question's order; a failed one shows its error", async () => {
  await renderAnswer(
    [
      ...mentionCall(0, 7, "Spend at most 500 dollars."),
      ...mentionCall(1, 8, "Go in May."),
      ...mentionCall(2, 9, "", "error"),
      STOP,
    ],
    [BUDGET, TRAVEL, { type: "agent", persona_id: 9, name: "Hotels" }]
  );
  expect(labelNames()).toEqual(["Budget", "Travel", "Hotels"]);
  const [good, second, failed] = blocks();
  expect(good).toHaveTextContent("Spend at most 500 dollars.");
  expect(second).toHaveTextContent("Go in May.");
  expect(within(failed!).getByTestId("mention-answer-error")).toHaveTextContent(
    "Hotels could not finish its answer."
  );
});

test("an agent whose call a time limit closes before its result shows as stopped", async () => {
  const cut = mentionCall(0, 7, "").filter(
    ({ obj }) => obj.type !== PacketType.CUSTOM_TOOL_DELTA
  );
  await renderAnswer(
    [
      ...cut,
      {
        placement: { turn_index: 2, tab_index: 0 },
        obj: { type: PacketType.STOP, stop_reason: StopReason.TIMED_OUT },
      },
    ],
    [BUDGET]
  );
  const [block] = blocks();
  expect(block).toHaveTextContent("Stopped");
  expect(block).not.toHaveTextContent("Completed");
});

test.each([
  ["after the answers", () => ownText("Here is the plan.")],
  [
    "after input that the user sent below the answers",
    () => [FOLLOW_UP, ...ownText("Here is the plan.", 2)],
  ],
  [
    "after a thought of its own",
    () => [...ownThought(1), ...ownText("Here is the plan.", 2)],
  ],
])("the chat's agent continues under its own name %s", async (_, own) => {
  await renderAnswer(
    [...mentionCall(0, 7, "Spend at most 500 dollars."), ...own(), STOP],
    [BUDGET]
  );
  const labels = screen.getAllByTestId("answer-agent");
  expect(labelNames()).toEqual(["Budget", "Planner"]);
  const text = screen.getByText("Here is the plan.");
  expect(
    labels[1]!.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(blocks()[0]).not.toHaveTextContent("Here is the plan.");
});

test("an agent without a record or access still shows, with a fallback name", async () => {
  await renderAnswer([...mentionCall(0, 9, "Done."), STOP], []);
  expect(labelNames(blocks()[0])).toEqual(["Agent"]);
});

function ownThought(turn: number): Packet[] {
  const at = { turn_index: turn, tab_index: 0 };
  return [
    { placement: at, obj: { type: PacketType.REASONING_START } },
    {
      placement: at,
      obj: { type: PacketType.REASONING_DELTA, reasoning: "Nothing to add." },
    },
    { placement: at, obj: { type: PacketType.REASONING_DONE } },
    { placement: at, obj: { type: PacketType.SECTION_END } },
  ];
}

test("a named agent's answer has the toolbar of an answer under its text", async () => {
  await renderAnswer(
    [...mentionCall(0, 7, "Spend at most 500 dollars."), STOP],
    [BUDGET],
    false
  );
  const [block] = blocks();
  const footer = within(block!).getByTestId("mention-answer-footer");
  expect(
    within(footer).getByTestId("AgentMessage/copy-button")
  ).toBeInTheDocument();
  // The name has no controls of its own.
  expect(
    within(within(block!).getByTestId("answer-agent")).queryAllByRole("button")
  ).toHaveLength(0);
});

test.each([
  ["", []],
  [
    " also after input that the user sent during the turn",
    [
      {
        placement: { turn_index: 1, tab_index: 0 },
        obj: {
          type: PacketType.USER_MESSAGE,
          id: "follow-up",
          message: "Thanks.",
          mentions: [],
        },
      },
    ] satisfies Packet[],
  ],
])(
  "with a silent chat agent, Regenerate for the whole message is the last named answer's last control%s",
  async (_, input) => {
    const onRegenerate = jest.fn(() => async () => {});
    const llmManager = {
      currentLlm: { name: "p", provider: "openai", modelName: "gpt-5" },
    } as unknown as LlmManager;
    const packets = [
      ...mentionCall(0, 7, "Spend at most 500 dollars."),
      ...mentionCall(1, 8, "Go in May."),
      ...input,
      STOP,
    ];
    render(
      <AgentMessage
        rawPackets={packets}
        packetCount={packets.length}
        restoredPacketCount={packets.length}
        chatState={chatState}
        nodeId={2}
        messageId={12}
        parentMessage={question([BUDGET, TRAVEL])}
        llmManager={llmManager}
        onRegenerate={onRegenerate}
        disableTTS
      />
    );
    await act(async () => {});
    const [first, last] = blocks();
    expect(within(first!).queryByTestId("AgentMessage/regenerate")).toBeNull();
    const lastButtons = within(
      within(last!).getByTestId("mention-answer-footer")
    ).getAllByRole("button");
    expect(lastButtons.at(-1)).toBe(
      screen.getByTestId("AgentMessage/regenerate")
    );
    expect(lastButtons.at(-1)).toHaveAccessibleName(
      "Run the whole message again"
    );
    // One row of controls for the turn: the chat agent shows no footer.
    expect(screen.queryByTestId("AgentMessage/footer")).toBeNull();
  }
);

test("each named answer resolves its citations with its own run's numbers", () => {
  const cited = (tab: number, documentId: string): GroupedPacket => {
    const call = mentionCall(tab, 7 + tab, "See [1].");
    return {
      turn_index: 0,
      tab_index: tab,
      packets: call,
      nestedCalls: [],
      codeMode: null,
      // The agent's own packets nest under the call.
      streamPackets: [
        ...call,
        {
          placement: { turn_index: 0, tab_index: tab, sub_turn_index: 0 },
          obj: {
            type: PacketType.CITATION_INFO,
            citation_number: 1,
            document_id: documentId,
          },
        },
      ],
    };
  };
  expect(groupCitations(cited(0, "budget-doc"))).toEqual({ 1: "budget-doc" });
  expect(groupCitations(cited(1, "travel-doc"))).toEqual({ 1: "travel-doc" });
});

function ownStep(turn: number): Packet[] {
  const at = { turn_index: turn, tab_index: 0 };
  return [
    {
      placement: at,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "memory",
        display_name: "Checked memory",
      },
    },
    {
      placement: at,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: "memory",
        response_type: "text",
        data: "notes",
      },
    },
    { placement: at, obj: { type: PacketType.SECTION_END } },
  ];
}

test.each([
  [
    "only thinks: nothing of its own",
    () => ownThought(1),
    ["Budget"],
    "Thought",
  ],
  [
    "only reads and ends quietly: nothing of its own",
    () => [...ownStep(1), QUIET_END],
    ["Budget"],
    "Checked memory",
  ],
  [
    "ends its turn quietly: none of the text it wrote then",
    () => [...ownText("The Budget agent answered fully."), QUIET_END],
    ["Budget"],
    "The Budget agent answered fully.",
  ],
])("a chat agent after the answers that %s", async (_, own, labels, hidden) => {
  await renderAnswer(
    [...mentionCall(0, 7, "Spend at most 500 dollars."), ...own(), STOP],
    [BUDGET]
  );
  expect(labelNames()).toEqual(labels);
  expect(screen.queryByText(hidden)).not.toBeInTheDocument();
});

test("a chat agent's step stays when the turn does not end quietly", async () => {
  await renderAnswer(
    [...mentionCall(0, 7, "Spend at most 500 dollars."), ...ownStep(1), STOP],
    [BUDGET]
  );
  expect(labelNames()).toEqual(["Budget", "Planner"]);
});

test.each([
  ["a quiet end hides it", [QUIET_END], false],
  ["without a quiet end it shows", [], true],
])(
  "a reload of a turn whose chat agent wrote end_turn text is complete: %s",
  async (_, quiet: Packet[], textShown) => {
    const llmManager = {
      currentLlm: { name: "p", provider: "openai", modelName: "gpt-5" },
    } as unknown as LlmManager;
    // Replayed packets: the whole response arrives at once.
    const packets = [
      ...mentionCall(0, 7, "Spend at most 500 dollars."),
      ...ownText("The Budget agent answered fully."),
      ...quiet,
      STOP,
    ];
    render(
      <AgentMessage
        rawPackets={packets}
        packetCount={packets.length}
        restoredPacketCount={packets.length}
        chatState={chatState}
        nodeId={2}
        messageId={12}
        parentMessage={question([BUDGET])}
        llmManager={llmManager}
        onRegenerate={jest.fn(() => async () => {})}
        disableTTS
      />
    );
    await act(async () => {});
    expect(
      screen.queryByText("The Budget agent answered fully.") !== null
    ).toBe(textShown);
    expect(await screen.findByTestId("AgentMessage/regenerate")).toBeVisible();
  }
);

test.each([
  ["a quiet end hides its text and label", [QUIET_END], ["Budget"], false],
  ["without a quiet end its text shows", [], ["Budget", "Planner"], true],
])(
  "after input sent while the named agents ran, the chat agent's end_turn text: %s",
  async (_, quiet: Packet[], labels, textShown) => {
    await renderAnswer(
      [
        ...mentionCall(0, 7, "Spend at most 500 dollars."),
        FOLLOW_UP,
        ...ownText("The Budget agent answered fully.", 2),
        ...quiet,
        { ...STOP, placement: { turn_index: 3, tab_index: 0 } },
      ],
      [BUDGET]
    );
    expect(labelNames()).toEqual(labels);
    expect(
      screen.queryByText("The Budget agent answered fully.") !== null
    ).toBe(textShown);
  }
);

test("a named agent's card checks its amounts against the question", async () => {
  const packets = [
    ...mentionCall(
      0,
      7,
      '~~~dil\n<card title="T"><chart labels={["A","B"]} unit="usd"><series data={[4,8]}/></chart></card>\n~~~'
    ),
    QUIET_END,
    STOP,
  ];
  render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      restoredPacketCount={packets.length}
      chatState={chatState}
      nodeId={2}
      messageId={12}
      parentMessage={{
        ...question([BUDGET]),
        message: "@Budget chart $4k and $8k",
      }}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(/1,000/);
});
