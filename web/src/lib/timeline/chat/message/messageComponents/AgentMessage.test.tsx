import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { Message } from "@/app/app/types";
import { upsertMessages } from "@/app/app/services/messageTree";
import {
  Packet,
  PacketType,
  StopReason,
} from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import en from "@/i18n/messages/en.json";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import type { MinimalAgent } from "@/lib/agents/types";
import { ValidSources } from "@/lib/connectors/types/source";
import {
  PublishedFilesPanelContext,
  type PublishedFilesPanel,
} from "@/lib/chat/filesPanel";

const mockStreamTTS = jest.fn();
const mockStopTTS = jest.fn();

jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    resetTTS: jest.fn(),
    streamTTS: mockStreamTTS,
    stopTTS: mockStopTTS,
    revealedCharCount: 0,
    autoPlayback: false,
    isAudioSyncActive: false,
    activeMessageNodeId: null,
    isAwaitingAutoPlaybackStart: false,
  }),
}));

jest.mock(
  "@/lib/timeline/chat/message/messageComponents/CustomToolAuthCard",
  () => ({
    __esModule: true,
    default: ({
      toolName,
      onConnected,
    }: {
      toolName: string;
      onConnected: () => void;
    }) => (
      <button type="button" onClick={onConnected}>
        Connect {toolName}
      </button>
    ),
  })
);

const SESSION_ID = "session-1";
const USER_NODE_ID = 1;
const OLD_ANSWER_NODE_ID = 2;
const NEW_USER_NODE_ID = 3;
const NEW_ANSWER_NODE_ID = 4;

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

const chatState: FullChatState = { agent };

const placement = { turn_index: 0, tab_index: 0 };
const answerPackets: Packet[] = [
  {
    placement,
    obj: {
      type: PacketType.MESSAGE_START,
      id: "answer",
      content: "",
      final_documents: null,
    },
  },
  {
    placement,
    obj: { type: PacketType.MESSAGE_DELTA, content: "A quick answer." },
  },
  {
    placement,
    obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
  },
];

function message(
  nodeId: number,
  parentNodeId: number | null,
  type: Message["type"]
): Message {
  return {
    nodeId,
    parentNodeId,
    type,
    message: "",
    files: [],
    toolCall: null,
    packets: [],
  };
}

function seedSessionAwaitingAnswer() {
  const messageTree = upsertMessages(
    new Map(),
    [
      message(USER_NODE_ID, null, "user"),
      message(OLD_ANSWER_NODE_ID, USER_NODE_ID, "assistant"),
      message(NEW_USER_NODE_ID, OLD_ANSWER_NODE_ID, "user"),
      message(NEW_ANSWER_NODE_ID, NEW_USER_NODE_ID, "assistant"),
    ],
    true
  );
  const store = useChatSessionStore.getState();
  store.createSession(SESSION_ID, {
    messageTree,
    chatState: "input",
  });
  store.setCurrentSession(SESSION_ID);
}

async function openRun() {
  await act(async () => {});
  const fold = screen.queryByRole("button", { name: /^\d+ steps?$/ });
  if (fold?.getAttribute("aria-expanded") === "false") {
    await act(async () => fold.click());
  }
  for (const step of screen.queryAllByRole("button", { expanded: false })) {
    await act(async () => step.click());
  }
}

let fetchMock: jest.SpyInstance;

beforeEach(() => {
  fetchMock = mockFetch({ [SWR_KEYS.tools]: [], [SWR_KEYS.integrations]: [] });
});

afterEach(() => {
  fetchMock.mockRestore();
  useChatSessionStore.setState({ currentSessionId: null, sessions: new Map() });
  jest.useRealTimers();
});

test("parallel searches render as separate steps in order", async () => {
  seedSessionAwaitingAnswer();
  const packets: Packet[] = [
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "search_tool_start", is_internet_search: false },
    },
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "search_tool_queries_delta", queries: ["company policy"] },
    },
    {
      placement: { turn_index: 0, tab_index: 1 },
      obj: { type: "search_tool_start", is_internet_search: true },
    },
    {
      placement: { turn_index: 0, tab_index: 1 },
      obj: { type: "search_tool_queries_delta", queries: ["public policy"] },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    await openRun();
    const internal = await screen.findByText("Searching internal documents...");
    const web = screen.getAllByText("Searching the web...").at(-1);
    expect(web).toBeDefined();
    expect(
      internal.compareDocumentPosition(web!) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(screen.getByText("company policy")).toBeInTheDocument();
    expect(screen.getByText("public policy")).toBeInTheDocument();
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test.each([undefined, 0])(
  "restored steps and output appear immediately (tab: %s)",
  (tabIndex) => {
    seedSessionAwaitingAnswer();
    const placement = { turn_index: 0, tab_index: tabIndex };
    const packets: Packet[] = [
      {
        placement,
        obj: { type: "search_tool_start", is_internet_search: false },
      },
      {
        placement,
        obj: { type: "search_tool_queries_delta", queries: ["internal"] },
      },
      {
        placement: { turn_index: 0, tab_index: 1 },
        obj: { type: "search_tool_start", is_internet_search: true },
      },
      {
        placement: { turn_index: 0, tab_index: 1 },
        obj: { type: "search_tool_queries_delta", queries: ["web"] },
      },
      {
        placement: { turn_index: 0, tab_index: 1 },
        obj: { type: "section_end" },
      },
    ];
    const view = render(
      <AgentMessage
        rawPackets={packets}
        packetCount={packets.length}
        restoredPacketCount={packets.length}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        hideFooter
        disableTTS
      />
    );
    try {
      // The run works, so it is open; its steps start closed.
      for (const step of screen.getAllByRole("button", { expanded: false })) {
        act(() => step.click());
      }
      expect(
        screen.getByText("Searching internal documents...")
      ).toBeInTheDocument();
      expect(screen.getByText("internal")).toBeInTheDocument();
      expect(screen.getByText("web")).toBeInTheDocument();
      const withAnswer: Packet[] = [
        ...packets,
        {
          placement: { turn_index: 1, tab_index: tabIndex },
          obj: {
            type: "message_start",
            id: "answer",
            content: "Restored answer is already visible.",
            final_documents: null,
          },
        },
      ];
      view.rerender(
        <AgentMessage
          rawPackets={withAnswer}
          packetCount={withAnswer.length}
          restoredPacketCount={withAnswer.length}
          chatState={chatState}
          nodeId={NEW_ANSWER_NODE_ID}
          llmManager={null}
          hideFooter
          disableTTS
        />
      );
      expect(
        screen.getByText("Restored answer is already visible.")
      ).toBeInTheDocument();
      expect(screen.queryByTestId("onyx-ai-message")).not.toBeInTheDocument();
    } finally {
      view.unmount();
    }
  }
);

test.each([0, 1])(
  "live text remains animated after a restored prefix of %s packets",
  (restoredCount) => {
    jest.useFakeTimers();
    const matchMedia = window.matchMedia;
    window.matchMedia = (query) => ({ ...matchMedia(query), matches: false });
    seedSessionAwaitingAnswer();
    const packets: Packet[] = [
      {
        placement,
        obj: {
          type: "message_start",
          id: "answer",
          content: restoredCount ? "Saved answer. " : "",
          final_documents: null,
        },
      },
    ];
    const props = {
      chatState,
      nodeId: NEW_ANSWER_NODE_ID,
      llmManager: null,
      hideFooter: true,
      disableTTS: true,
      restoredPacketCount: restoredCount,
    };
    const view = render(
      <AgentMessage
        {...props}
        rawPackets={packets}
        packetCount={packets.length}
      />
    );
    try {
      for (let index = 0; index < 3; index++) {
        packets.push({
          placement,
          obj: {
            type: "message_delta",
            content: "New streaming words continue to appear smoothly. ",
          },
        });
        const previous = view.container.textContent ?? "";
        view.rerender(
          <AgentMessage
            {...props}
            rawPackets={packets}
            packetCount={packets.length}
          />
        );
        act(() => {
          jest.advanceTimersByTime(32);
        });
        const firstFrame = view.container.textContent ?? "";
        expect(firstFrame.length).toBeGreaterThan(previous.length);
        expect(firstFrame).not.toContain(
          "New streaming words continue to appear smoothly. "
            .repeat(index + 1)
            .trim()
        );
        act(() => {
          jest.advanceTimersByTime(32);
        });
        expect((view.container.textContent ?? "").length).toBeGreaterThan(
          firstFrame.length
        );
      }
    } finally {
      view.unmount();
      window.matchMedia = matchMedia;
      jest.useRealTimers();
    }
  }
);

test.each([StopReason.FINISHED, StopReason.USER_CANCELLED])(
  "after a stop (%s), the cursor stays at the end of the text the typewriter still reveals",
  (stopReason) => {
    jest.useFakeTimers();
    const matchMedia = window.matchMedia;
    window.matchMedia = (query) => ({ ...matchMedia(query), matches: false });
    seedSessionAwaitingAnswer();
    const text =
      "A long answer that the typewriter reveals over several frames. ".repeat(
        4
      );
    const packets: Packet[] = [
      {
        placement,
        obj: {
          type: "message_start",
          id: "answer",
          content: "",
          final_documents: null,
        },
      },
    ];
    const props = {
      chatState,
      nodeId: NEW_ANSWER_NODE_ID,
      llmManager: null,
      hideFooter: true,
      disableTTS: true,
    };
    const view = render(
      <AgentMessage
        {...props}
        rawPackets={packets}
        packetCount={packets.length}
      />
    );
    const marker = () =>
      view.container.querySelector("[data-response-cursor='text']");
    try {
      packets.push({
        placement,
        obj: { type: "message_delta", content: text },
      });
      view.rerender(
        <AgentMessage
          {...props}
          rawPackets={packets}
          packetCount={packets.length}
        />
      );
      act(() => {
        jest.advanceTimersByTime(32);
      });
      packets.push({
        placement,
        obj: { type: "stop", stop_reason: stopReason },
      });
      view.rerender(
        <AgentMessage
          {...props}
          rawPackets={packets}
          packetCount={packets.length}
        />
      );
      act(() => {
        jest.advanceTimersByTime(16);
      });
      // Part of the text is still to come, and the cursor sits after it.
      expect(view.container.textContent).not.toContain(text.trim());
      expect(marker()).not.toBeNull();
      expect(marker()?.nextSibling).toBeNull();

      act(() => {
        jest.advanceTimersByTime(2000);
      });
      expect(view.container.textContent).toContain(text.trim());
      expect(marker()).toBeNull();
    } finally {
      view.unmount();
      window.matchMedia = matchMedia;
      jest.useRealTimers();
    }
  }
);

test("live text shows at once when the user prefers reduced motion", () => {
  jest.useFakeTimers();
  seedSessionAwaitingAnswer();
  const packets: Packet[] = [
    {
      placement,
      obj: {
        type: "message_start",
        id: "answer",
        content: "",
        final_documents: null,
      },
    },
  ];
  const props = {
    chatState,
    nodeId: NEW_ANSWER_NODE_ID,
    llmManager: null,
    hideFooter: true,
    disableTTS: true,
  };
  const view = render(
    <AgentMessage
      {...props}
      rawPackets={packets}
      packetCount={packets.length}
    />
  );
  try {
    packets.push({
      placement,
      obj: {
        type: "message_delta",
        content: "Every word shows without the typewriter.",
      },
    });
    view.rerender(
      <AgentMessage
        {...props}
        rawPackets={packets}
        packetCount={packets.length}
      />
    );
    expect(view.container.textContent).toContain(
      "Every word shows without the typewriter."
    );
  } finally {
    view.unmount();
  }
});

test("a failed streaming answer stops its existing autoplay session", async () => {
  mockStreamTTS.mockClear();
  mockStopTTS.mockClear();
  const props = {
    nodeId: 102,
    chatState,
    parentMessage: message(101, null, "user"),
    llmManager: null,
    hideFooter: true,
    packetCount: 1,
    rawPackets: answerPackets.slice(0, 1),
  };
  const view = render(<AgentMessage {...props} />);
  view.rerender(
    <AgentMessage
      {...props}
      rawPackets={answerPackets.slice(0, 2)}
      packetCount={2}
    />
  );
  await waitFor(() => expect(mockStreamTTS).toHaveBeenCalled());
  view.rerender(
    <AgentMessage
      {...props}
      rawPackets={answerPackets.slice(0, 2)}
      packetCount={2}
      disableTTS
    />
  );
  expect(mockStopTTS).toHaveBeenCalledTimes(1);
});

describe("a replay that rebuilds the packets", () => {
  const start = (): Packet => ({
    placement,
    obj: {
      type: PacketType.MESSAGE_START,
      id: "answer",
      content: "",
      final_documents: null,
    },
  });
  const delta = (content: string): Packet => ({
    placement,
    obj: { type: PacketType.MESSAGE_DELTA, content },
  });
  const stop = (): Packet => ({ placement, obj: { type: PacketType.STOP } });
  const props = {
    nodeId: 202,
    chatState,
    parentMessage: message(201, null, "user"),
    llmManager: null,
    hideFooter: true,
    disableTTS: true,
  };

  test("a longer replay replaces the output of a lost stream", async () => {
    const lost = [start(), delta("Kept text."), stop()];
    const view = render(
      <AgentMessage {...props} rawPackets={lost} packetCount={lost.length} />
    );
    expect(await screen.findByText("Kept text.")).toBeInTheDocument();

    const replay = [
      start(),
      delta("Kept text."),
      delta(" Replayed text."),
      delta(" Live text."),
    ];
    view.rerender(
      <AgentMessage
        {...props}
        rawPackets={replay}
        packetCount={replay.length}
      />
    );

    expect(
      await screen.findByText("Kept text. Replayed text. Live text.")
    ).toBeInTheDocument();
  });

  test("a replay of the same length replaces the shown packets", async () => {
    const saved = [start(), delta("Old text."), stop()];
    const view = render(
      <AgentMessage {...props} rawPackets={saved} packetCount={saved.length} />
    );
    expect(await screen.findByText("Old text.")).toBeInTheDocument();

    const replay = [start(), delta("New text."), stop()];
    view.rerender(
      <AgentMessage
        {...props}
        rawPackets={replay}
        packetCount={replay.length}
      />
    );

    expect(await screen.findByText("New text.")).toBeInTheDocument();
  });
});

test("a timed out answer explains its deadline without claiming the user stopped it", async () => {
  seedSessionAwaitingAnswer();
  const packets: Packet[] = [
    ...answerPackets.slice(0, -1),
    {
      placement,
      obj: { type: PacketType.STOP, stop_reason: StopReason.TIMED_OUT },
    },
  ];
  render(
    <AgentMessage
      rawPackets={packets}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  expect(
    await screen.findByText(
      "The response stopped because it reached its time limit."
    )
  ).toBeInTheDocument();
  expect(screen.queryByText("User stopped generation")).not.toBeInTheDocument();
});

test("code mode reads as the tool calls it makes", async () => {
  seedSessionAwaitingAnswer();
  const cell = { turn_index: 0, tab_index: 0 };
  const waited = { turn_index: 1, tab_index: 0 };
  const lookup = (at: typeof cell, done: boolean): Packet[] => [
    {
      placement: { ...at, sub_turn_index: 0 },
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "lookup_orders",
        display_name: "lookup_orders",
      },
    },
    ...(done
      ? ([
          {
            placement: { ...at, sub_turn_index: 0 },
            obj: {
              type: PacketType.CUSTOM_TOOL_DELTA,
              tool_name: "lookup_orders",
              display_name: "lookup_orders",
              response_type: "text",
              data: "3 orders",
            },
          },
          {
            placement: { ...at, sub_turn_index: 0 },
            obj: { type: PacketType.SECTION_END },
          },
        ] as Packet[])
      : []),
  ];
  const answer = { turn_index: 2, tab_index: 0 };
  const packets: Packet[] = [
    {
      placement: cell,
      obj: { type: PacketType.CODE_MODE_START, code: "await lookup_orders()" },
    },
    ...lookup(cell, false),
    {
      placement: cell,
      obj: {
        type: PacketType.CODE_MODE_DELTA,
        stdout: "started\n",
        status: "running",
        cell_id: 1,
        observation: 0,
      },
    },
    { placement: cell, obj: { type: PacketType.SECTION_END } },
    {
      placement: waited,
      obj: {
        type: PacketType.CODE_MODE_START,
        code: "",
        cell_id: 1,
        observation: 1,
      },
    },
    ...lookup(waited, true),
    {
      placement: waited,
      obj: {
        type: PacketType.CODE_MODE_DELTA,
        stdout: "done\n",
        status: "completed",
        cell_id: 1,
        observation: 1,
      },
    },
    { placement: waited, obj: { type: PacketType.SECTION_END } },
    {
      placement: answer,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "answer",
        content: "",
        final_documents: null,
      },
    },
    {
      placement: answer,
      obj: { type: PacketType.MESSAGE_DELTA, content: "You have 3 orders." },
    },
    {
      placement: answer,
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      restoredPacketCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    expect(await screen.findByText("You have 3 orders.")).toBeInTheDocument();
    // One cell, observed twice, made one call.
    await openRun();
    const timeline = view.container;
    await waitFor(() =>
      expect(screen.getAllByText(/lookup_orders/)).toHaveLength(1)
    );
    expect(timeline).not.toHaveTextContent(
      /Ran code|cell|continues|started|await lookup_orders|Analyz/i
    );
  } finally {
    view.unmount();
  }
});

/** Matches the element whose text is `text`, across its spans (e.g. a code
 * span for a tool's name). */
function wholeText(text: string) {
  return (_content: string, element: Element | null) =>
    element?.textContent === text &&
    Array.from(element.children).every((child) => child.textContent !== text);
}

test("a later report of a code mode call replaces what the step shows", async () => {
  seedSessionAwaitingAnswer();
  const cell = { turn_index: 0, tab_index: 0 };
  const waited = { turn_index: 1, tab_index: 0 };
  const call = { sub_turn_index: 0 };
  const output = (at: typeof cell, data: string): Packet => ({
    placement: { ...at, ...call },
    obj: {
      type: PacketType.CUSTOM_TOOL_DELTA,
      tool_name: "lookup_orders",
      response_type: "text",
      data,
    },
  });
  const start = (at: typeof cell): Packet => ({
    placement: { ...at, ...call },
    obj: {
      type: PacketType.CUSTOM_TOOL_START,
      tool_name: "lookup_orders",
      display_name: "lookup_orders",
    },
  });
  // The call is running when the program yields; the wait observation
  // reports it again with as many packets.
  const yielded: Packet[] = [
    { placement: cell, obj: { type: PacketType.CODE_MODE_START, code: "" } },
    start(cell),
    output(cell, "checking"),
    output(cell, "checking more"),
    {
      placement: cell,
      obj: {
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "running",
        cell_id: 1,
      },
    },
    { placement: cell, obj: { type: PacketType.SECTION_END } },
  ];
  const completed: Packet[] = [
    ...yielded,
    {
      placement: waited,
      obj: { type: PacketType.CODE_MODE_START, code: "", cell_id: 1 },
    },
    start(waited),
    output(waited, "3 orders"),
    {
      placement: { ...waited, ...call },
      obj: { type: PacketType.SECTION_END },
    },
  ];
  const renderMessage = (packets: Packet[]) => (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  const view = render(renderMessage(yielded));
  try {
    await openRun();
    expect(await screen.findByText("checking more")).toBeInTheDocument();

    view.rerender(renderMessage(completed));
    expect(
      await screen.findByText(wholeText("Executed lookup_orders"))
    ).toBeInTheDocument();
    expect(screen.getByText("3 orders")).toBeInTheDocument();
    expect(screen.queryByText("checking more")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a parked program's call waits on its step, and once decided leaves no record", async () => {
  seedSessionAwaitingAnswer();
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  const cell = { turn_index: 0, tab_index: 0 };
  const nested = { ...cell, sub_turn_index: 0 };
  // As the live stream and the reload of a parked response both send it:
  // the call's start, then its request, on the call.
  const packets: Packet[] = [
    {
      placement: cell,
      obj: { type: PacketType.CODE_MODE_START, code: "await create_issue()" },
    },
    {
      placement: nested,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "mcp__github__create_issue",
        display_name: "Create issue",
      },
    },
    {
      placement: nested,
      obj: {
        type: PacketType.TOOL_APPROVAL_REQUEST,
        approval_id: "approval",
        tool_call_id: "program-call",
        tool_name: "mcp__github__create_issue",
        display_name: "Create issue",
        arguments: { title: "Fix login" },
        agent_name: null,
      },
    },
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.STOP, stop_reason: StopReason.AWAITING_USER },
    },
  ];
  const view = render(renderLive(packets));
  try {
    expect(
      await screen.findByText("Waiting for your approval...")
    ).toBeInTheDocument();
    // The waiting step shows the call's name, with no verb.
    expect(screen.getByText(wholeText("Create issue"))).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent(/Executing/);
    // Only the step says that it waits.
    expect(screen.getAllByText("Waiting for your approval...")).toHaveLength(1);
    expect(screen.queryByTestId("tool-approval-card")).not.toBeInTheDocument();

    // A decision this client made ends the wait before its packet arrives.
    act(() =>
      useToolRequestUi.setState({
        localStatuses: new Map([["approval", "approved"]]),
      })
    );
    expect(
      screen.queryByText("Waiting for your approval...")
    ).not.toBeInTheDocument();

    const resolved: Packet[] = [
      ...packets,
      {
        placement: nested,
        obj: {
          type: PacketType.TOOL_APPROVAL_RESOLVED,
          approval_id: "approval",
          outcome: "approved",
        },
      },
    ];
    view.rerender(renderLive(resolved));
    expect(view.container).not.toHaveTextContent(/Approved|Waiting/);
    expect(screen.queryByTestId("tool-approval-card")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test.each([
  ["waiting", null, "Waiting for your approval..."],
  ["rejected", "rejected", "Not run: rejected"],
] as const)(
  "a built-in tool's %s step shows the call's name from its request, not its running title",
  async (_, outcome, note) => {
    seedSessionAwaitingAnswer();
    useToolRequestUi.setState({
      localStatuses: new Map(),
      localAnswers: new Map(),
      nudge: null,
    });
    const call = { turn_index: 0, tab_index: 0 };
    const packets: Packet[] = [
      {
        placement: call,
        obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: true },
      },
      {
        placement: call,
        obj: {
          type: PacketType.TOOL_APPROVAL_REQUEST,
          approval_id: "approval",
          tool_call_id: "call",
          tool_name: "web_search",
          display_name: "Web search",
          arguments: { query: "onyx" },
          agent_name: null,
          app_name: "Onyx",
        },
      },
      ...(outcome === null
        ? []
        : [
            {
              placement: call,
              obj: {
                type: PacketType.TOOL_APPROVAL_RESOLVED,
                approval_id: "approval",
                outcome,
              },
            } satisfies Packet,
          ]),
      {
        placement: { turn_index: 0 },
        obj: { type: PacketType.STOP, stop_reason: StopReason.AWAITING_USER },
      },
    ];
    const view = render(renderLive(packets));
    try {
      expect(await screen.findByText(note)).toBeInTheDocument();
      expect(
        screen.getByText(wholeText("Web search in Onyx"))
      ).toBeInTheDocument();
      expect(view.container).not.toHaveTextContent(/Searching the web/);
    } finally {
      view.unmount();
    }
  }
);

test("a background agent's request leaves the step of the call that started it as it is", async () => {
  seedSessionAwaitingAnswer();
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  const call = { turn_index: 0, tab_index: 0 };
  const packets: Packet[] = [
    {
      placement: call,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "mcp__github__close_issue",
        display_name: "Close issue",
      },
    },
    {
      placement: call,
      obj: {
        type: PacketType.TOOL_APPROVAL_REQUEST,
        approval_id: "agent-approval",
        tool_call_id: "call",
        tool_name: "mcp__github__create_issue",
        display_name: "Create issue",
        arguments: {},
        agent_name: "Researcher",
      },
    },
    { placement: call, obj: { type: PacketType.SECTION_END } },
  ];
  const view = render(renderLive(packets));
  try {
    expect(
      await screen.findByText(wholeText("Executed Close issue"))
    ).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent(/Waiting for your approval/);
  } finally {
    view.unmount();
  }
});

test.each([
  ["disabled", "Not run: blocked by policy"],
  ["rejected", "Not run: rejected"],
] as const)(
  "a program call whose approval ended %s says on its step that it did not run",
  async (outcome, note) => {
    // The packets of a program call blocked mid-wait (ENG-4816): its
    // approval packets sit on the call, at its sub_turn_index.
    seedSessionAwaitingAnswer();
    const cell = { turn_index: 0, tab_index: 0 };
    const call = { ...cell, sub_turn_index: 0 };
    const answer = { turn_index: 1, tab_index: 0 };
    const packets: Packet[] = [
      {
        placement: cell,
        obj: { type: PacketType.CODE_MODE_START, code: "await get_user()" },
      },
      {
        placement: call,
        obj: {
          type: PacketType.TOOL_APPROVAL_REQUEST,
          approval_id: "approval",
          tool_call_id: "program:0",
          tool_name: "mcp__Api43__getAuthenticatedUser",
          display_name: "Get the authenticated GitHub user",
          arguments: {},
          agent_name: null,
        },
      },
      {
        placement: call,
        obj: {
          type: PacketType.TOOL_APPROVAL_RESOLVED,
          approval_id: "approval",
          outcome,
        },
      },
      {
        placement: call,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "mcp__Api43__getAuthenticatedUser",
          display_name: "Get the authenticated GitHub user",
        },
      },
      {
        placement: call,
        obj: {
          type: PacketType.ERROR,
          message: '"Get the authenticated GitHub user" is blocked.',
        },
      },
      { placement: call, obj: { type: PacketType.SECTION_END } },
      {
        placement: cell,
        obj: {
          type: PacketType.CODE_MODE_DELTA,
          stdout: "",
          status: "completed",
          cell_id: 2,
        },
      },
      { placement: cell, obj: { type: PacketType.SECTION_END } },
      {
        placement: answer,
        obj: {
          type: PacketType.MESSAGE_START,
          id: "answer",
          content: "",
          final_documents: null,
        },
      },
      {
        placement: answer,
        obj: { type: PacketType.MESSAGE_DELTA, content: "It did not run." },
      },
      {
        placement: answer,
        obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
      },
    ];
    const view = render(
      <AgentMessage
        rawPackets={packets}
        packetCount={packets.length}
        restoredPacketCount={packets.length}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        hideFooter
        disableTTS
      />
    );
    try {
      expect(await screen.findByText("It did not run.")).toBeInTheDocument();
      await openRun();
      // The step keeps the call's name; the note says why it did not run.
      const step = await screen.findByText(
        wholeText("Get the authenticated GitHub user")
      );
      expect(view.container).not.toHaveTextContent(/was blocked/);
      expect(view.container).not.toHaveTextContent(/Executed/);
      // The call did not run, so it did not fail.
      expect(screen.queryByText("Failed")).not.toBeInTheDocument();
      const notes = await screen.findAllByText(note);
      expect(notes.some((noteText) => follows(step, noteText))).toBe(true);
      expect(view.container).not.toHaveTextContent(/approved/i);
    } finally {
      view.unmount();
    }
  }
);

test("a program call that a wait call reports keeps the approval from the program's card", async () => {
  // The call asks while execute_code's card shows the program; the program
  // then continues on a wait card, which reports the call's end.
  seedSessionAwaitingAnswer();
  const cell = { turn_index: 0, tab_index: 0 };
  const waited = { turn_index: 1, tab_index: 0 };
  const answer = { turn_index: 2, tab_index: 0 };
  const start = (at: typeof cell): Packet => ({
    placement: { ...at, sub_turn_index: 1 },
    obj: {
      type: PacketType.CUSTOM_TOOL_START,
      tool_name: "mcp__github__close_issue",
      display_name: "Close issue",
    },
  });
  const packets: Packet[] = [
    {
      placement: cell,
      obj: { type: PacketType.CODE_MODE_START, code: "await close_issue()" },
    },
    start(cell),
    ...approvalPackets(
      { ...cell, sub_turn_index: 1 },
      "approval",
      "Close issue"
    ).map((packet) =>
      packet.obj.type === PacketType.TOOL_APPROVAL_RESOLVED
        ? { ...packet, obj: { ...packet.obj, outcome: "rejected" as const } }
        : packet
    ),
    {
      placement: cell,
      obj: {
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "running",
        cell_id: 1,
        observation: 0,
      },
    },
    { placement: cell, obj: { type: PacketType.SECTION_END } },
    {
      placement: waited,
      obj: {
        type: PacketType.CODE_MODE_START,
        code: "",
        cell_id: 1,
        observation: 1,
      },
    },
    start(waited),
    {
      placement: { ...waited, sub_turn_index: 1 },
      obj: { type: PacketType.ERROR, message: "Rejected." },
    },
    {
      placement: { ...waited, sub_turn_index: 1 },
      obj: { type: PacketType.SECTION_END },
    },
    {
      placement: waited,
      obj: {
        type: PacketType.CODE_MODE_DELTA,
        stdout: "",
        status: "completed",
        cell_id: 1,
        observation: 1,
      },
    },
    { placement: waited, obj: { type: PacketType.SECTION_END } },
    {
      placement: answer,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "answer",
        content: "",
        final_documents: null,
      },
    },
    {
      placement: answer,
      obj: { type: PacketType.MESSAGE_DELTA, content: "It was rejected." },
    },
    {
      placement: answer,
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      restoredPacketCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    expect(await screen.findByText("It was rejected.")).toBeInTheDocument();
    await openRun();
    expect(
      await screen.findByText(wholeText("Close issue"))
    ).toBeInTheDocument();
    expect(screen.getByText("Not run: rejected")).toBeInTheDocument();
    expect(screen.queryByText("Failed")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

function approvalPackets(
  placement: Packet["placement"],
  approvalId: string,
  displayName: string
): Packet[] {
  return [
    {
      placement,
      obj: {
        type: PacketType.TOOL_APPROVAL_REQUEST,
        approval_id: approvalId,
        tool_call_id: approvalId,
        tool_name: "mcp__github__close_issue",
        display_name: displayName,
        arguments: { issue: 12 },
        agent_name: null,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.TOOL_APPROVAL_RESOLVED,
        approval_id: approvalId,
        outcome: "approved",
      },
    },
  ];
}

function follows(earlier: Element, later: Element): boolean {
  return Boolean(
    earlier.compareDocumentPosition(later) & Node.DOCUMENT_POSITION_FOLLOWING
  );
}

test("a decided approval leaves no record, and the steps keep their order", async () => {
  seedSessionAwaitingAnswer();
  const first = { turn_index: 0, tab_index: 0 };
  const second = { turn_index: 0, tab_index: 1 };
  const packets: Packet[] = [
    {
      placement: first,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "mcp__github__close_issue",
        display_name: "Close issue",
      },
    },
    {
      placement: second,
      obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: true },
    },
    ...approvalPackets(first, "approval", "Close issue"),
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const secondStep = (await screen.findAllByText("Searching the web..."))[0]!;
    const firstStep = screen.getAllByText(/Close issue/)[0]!;
    expect(follows(firstStep, secondStep)).toBe(true);
    expect(view.container).not.toHaveTextContent(/Approved/);
    expect(screen.queryByTestId("tool-approval-card")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

const closeIssueStart: Packet["obj"] = {
  type: PacketType.CUSTOM_TOOL_START,
  tool_name: "mcp__github__close_issue",
  display_name: "Close issue",
};

function renderLive(packets: Packet[]) {
  return (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
}

test("a waiting call's step says so in place, and stays in place once approved", async () => {
  seedSessionAwaitingAnswer();
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  const first = { turn_index: 0, tab_index: 0 };
  const second = { turn_index: 0, tab_index: 1 };
  const [request, resolution] = approvalPackets(
    first,
    "approval",
    "Close issue"
  );
  const waiting: Packet[] = [
    { placement: first, obj: closeIssueStart },
    {
      placement: second,
      obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: true },
    },
    {
      placement: second,
      obj: { type: "search_tool_queries_delta", queries: ["public policy"] },
    },
    request!,
  ];
  const view = render(renderLive(waiting));
  try {
    await openRun();
    expect(screen.getByText("public policy")).toBeVisible();
    const note = screen.getAllByText("Waiting for your approval...").at(-1)!;
    expect(follows(screen.getAllByText(/Close issue/)[0]!, note)).toBe(true);
    expect(screen.queryByTestId("tool-approval-card")).not.toBeInTheDocument();

    view.rerender(renderLive([...waiting, resolution!]));
    await waitFor(() =>
      expect(
        screen.queryByText("Waiting for your approval...")
      ).not.toBeInTheDocument()
    );
    expect(screen.getByText("public policy")).toBeVisible();
    expect(view.container).not.toHaveTextContent(/Approved/);
  } finally {
    view.unmount();
  }
});

test("a question waits on its step, then a typed answer shows as the user's message", async () => {
  seedSessionAwaitingAnswer();
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  const asked: Packet[] = [
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_QUESTION_REQUEST,
        agent_name: null,
        question_request_id: "question",
        tool_call_id: "call",
        questions: [
          {
            id: "scope",
            header: "Scope",
            question: "Which files should I change?",
            options: [
              { label: "All files", description: "Change every file." },
              { label: "Docs", description: "Only the docs." },
            ],
            multi_select: false,
          },
        ],
      },
    },
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.STOP, stop_reason: StopReason.AWAITING_USER },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={asked}
      packetCount={asked.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    expect(
      await screen.findByText("Waiting for your answer")
    ).toBeInTheDocument();
    expect(screen.getByText("Question")).toBeInTheDocument();
    expect(screen.queryByTestId("tool-question-card")).not.toBeInTheDocument();

    const answered: Packet[] = [
      asked[0]!,
      {
        placement: { turn_index: 0, tab_index: 0 },
        obj: {
          type: PacketType.TOOL_QUESTION_RESOLVED,
          question_request_id: "question",
          outcome: "answered",
          answered_via: "message",
          answers: null,
          message: "Only the README",
        },
      },
      {
        placement: { turn_index: 1, tab_index: 0 },
        obj: {
          type: PacketType.MESSAGE_START,
          id: "answer",
          content: "",
          final_documents: null,
        },
      },
      {
        placement: { turn_index: 1, tab_index: 0 },
        obj: { type: PacketType.MESSAGE_DELTA, content: "README updated." },
      },
      {
        placement: { turn_index: 1 },
        obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
      },
    ];
    view.rerender(
      <AgentMessage
        rawPackets={answered}
        packetCount={answered.length}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        hideFooter
        disableTTS
      />
    );
    const step = (await screen.findAllByText("Answered in the chat"))[0]!;
    expect(screen.queryByTestId("tool-question-card")).not.toBeInTheDocument();
    // The user's message comes after the question's step and before the
    // answer.
    expect(follows(step, screen.getByText("Only the README"))).toBe(true);
    expect(await screen.findByText("README updated.")).toBeInTheDocument();
    expect(
      screen.queryByText("Waiting for your answer")
    ).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("a pending connect request says it waits once, on its step", async () => {
  seedSessionAwaitingAnswer();
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  const packets: Packet[] = [
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "mcp__App9__post_message",
        display_name: "post_message",
      },
    },
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_QUESTION_REQUEST,
        agent_name: null,
        question_request_id: "connect",
        tool_call_id: "call",
        questions: [
          {
            id: "connect",
            header: "Connect",
            question: "Connect Slack to continue.",
            options: [],
            multi_select: false,
            connect: {
              integration_id: 9,
              name: "Slack",
              needs_admin: false,
              proactive: false,
            },
          },
        ],
      },
    },
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.STOP, stop_reason: StopReason.AWAITING_USER },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const step = (
      await screen.findByText(/^Waiting for you to connect/)
    ).closest("[data-run-step-id]");
    expect(step).toHaveTextContent("Waiting for you to connect Slack");
    expect(screen.queryByText(/^Waiting for your answer/)).toBeNull();
  } finally {
    view.unmount();
  }
});

test("the cursor waits under a question that the user answered on its card", async () => {
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  const packets: Packet[] = [
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: {
        type: PacketType.MESSAGE_START,
        id: "intro",
        content: "",
        final_documents: null,
      },
    },
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: PacketType.MESSAGE_DELTA, content: "Let me ask first." },
    },
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: PacketType.SECTION_END },
    },
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_QUESTION_REQUEST,
        agent_name: null,
        question_request_id: "question",
        tool_call_id: "call",
        questions: [
          {
            id: "scope",
            header: "Scope",
            question: "Which files should I change?",
            options: [{ label: "Docs", description: "Only the docs." }],
            multi_select: false,
          },
        ],
      },
    },
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_QUESTION_RESOLVED,
        question_request_id: "question",
        outcome: "answered",
        answered_via: "card",
        answers: [{ question_id: "scope", option_labels: ["Docs"] }],
        message: null,
      },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const step = (await screen.findAllByText(/question/i))[0]!;
    const markers = view.container.querySelectorAll("[data-response-cursor]");
    const last = markers.item(markers.length - 1);
    expect(last).not.toBeNull();
    expect(follows(step, last)).toBe(true);
  } finally {
    view.unmount();
  }
});

test("an answered question's step opens onto each question and its answer", async () => {
  const user = setupUser();
  const at = { turn_index: 0, tab_index: 0 };
  const packets: Packet[] = [
    {
      placement: at,
      obj: {
        type: PacketType.TOOL_QUESTION_REQUEST,
        agent_name: null,
        question_request_id: "question",
        tool_call_id: "call",
        questions: [
          {
            id: "scope",
            header: "Scope",
            question: "Which files should I change?",
            options: [{ label: "Docs", description: "Only the docs." }],
            multi_select: false,
          },
        ],
      },
    },
    {
      placement: at,
      obj: {
        type: PacketType.TOOL_QUESTION_RESOLVED,
        question_request_id: "question",
        outcome: "answered",
        answered_via: "card",
        answers: [
          {
            question_id: "scope",
            option_labels: ["Docs"],
            user_note: "and the README",
          },
        ],
        message: null,
      },
    },
    { placement: at, obj: { type: PacketType.SECTION_END } },
  ];
  const view = render(renderLive(packets));
  try {
    await user.click(
      await screen.findByRole("button", { name: /Answered 1 question/ })
    );
    expect(screen.getByText("Which files should I change?")).toBeVisible();
    expect(screen.getByText("Docs (and the README)")).toBeVisible();
  } finally {
    view.unmount();
  }
});

test("the cursor waits under an approved call that ends the run", async () => {
  seedSessionAwaitingAnswer();
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  const call = { turn_index: 0, tab_index: 0 };
  const packets: Packet[] = [
    {
      placement: call,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "mcp__github__close_issue",
        display_name: "Close issue",
      },
    },
    ...approvalPackets(call, "approval", "Close issue"),
    { placement: call, obj: { type: PacketType.SECTION_END } },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const step = (await screen.findAllByText(/Close issue/)).at(-1)!;
    const markers = view.container.querySelectorAll("[data-response-cursor]");
    const last = markers.item(markers.length - 1);
    expect(last).not.toBeNull();
    expect(follows(step, last)).toBe(true);
  } finally {
    view.unmount();
  }
});

test("finished text keeps the cursor's marker at its end while the turn works", () => {
  jest.useFakeTimers();
  const matchMedia = window.matchMedia;
  window.matchMedia = (query) => ({ ...matchMedia(query), matches: false });
  seedSessionAwaitingAnswer();
  const text = "Starting the searches in parallel.";
  const packets: Packet[] = [
    {
      placement,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "intro",
        content: "",
        final_documents: null,
      },
    },
    { placement, obj: { type: PacketType.MESSAGE_DELTA, content: text } },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    act(() => {
      jest.advanceTimersByTime(2000);
    });
    expect(view.container.textContent).toContain(text);
    const marker = view.container.querySelector(
      "[data-response-cursor='text']"
    );
    expect(marker).not.toBeNull();
    expect(marker?.nextSibling).toBeNull();
    expect(marker?.previousSibling?.textContent).toContain("parallel.");
  } finally {
    view.unmount();
    window.matchMedia = matchMedia;
    jest.useRealTimers();
  }
});

test("a running program shows working over a parallel turn", async () => {
  seedSessionAwaitingAnswer();
  const packets: Packet[] = [0, 1].map((tab_index) => ({
    placement: { turn_index: 0, tab_index },
    obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: false },
  }));
  packets.push({
    placement: { turn_index: 0, tab_index: 2 },
    obj: { type: PacketType.CODE_MODE_START, code: "" },
  });
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    expect(
      await screen.findAllByText("Searching internal documents...")
    ).toHaveLength(2);
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

test("an expanded step keeps its state when a call is inserted before it", async () => {
  seedSessionAwaitingAnswer();
  const cell = { turn_index: 0, tab_index: 0 };
  const call = (
    toolName: string,
    placement: Packet["placement"],
    data: string
  ): Packet[] => [
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: toolName,
        display_name: toolName,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type: "text",
        data,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
  const packets: Packet[] = [
    { placement: cell, obj: { type: PacketType.CODE_MODE_START, code: "" } },
    ...call("lookup_orders", { ...cell, sub_turn_index: 0 }, "3 orders"),
    ...call("weather", { turn_index: 0, tab_index: 1 }, "sunny"),
  ];
  const renderMessage = (packets: Packet[]) => (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      restoredPacketCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  const view = render(renderMessage(packets));
  try {
    await openRun();
    const weather = await screen.findByText("sunny");

    view.rerender(
      renderMessage([
        ...packets,
        ...call("lookup_refunds", { ...cell, sub_turn_index: 1 }, "1 refund"),
      ])
    );

    await screen.findByRole("button", {
      name: "Expand Executed lookup_refunds",
    });
    await openRun();
    expect(await screen.findByText("1 refund")).toBeInTheDocument();
    // The same node: React kept the step and its state, such as expanded.
    expect(screen.getByText("sunny")).toBe(weather);
  } finally {
    view.unmount();
  }
});

const WORKING = en.chat.messages.timeline.header.working.label;

test("a program without tool calls shows only a working header", async () => {
  seedSessionAwaitingAnswer();
  const cell = { turn_index: 0, tab_index: 0 };
  const running: Packet[] = [
    {
      placement: cell,
      obj: { type: PacketType.CODE_MODE_START, code: "print(sum(range(9)))" },
    },
    {
      placement: cell,
      obj: { type: PacketType.CODE_MODE_DELTA, stdout: "36\n" },
    },
  ];
  const renderMessage = (packets: Packet[]) => (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  const view = render(renderMessage(running));
  try {
    expect(await screen.findByText(WORKING)).toBeInTheDocument();
    expect(view.container).not.toHaveTextContent(/36|sum\(range|step/i);

    view.rerender(
      renderMessage([
        ...running,
        {
          placement: cell,
          obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
        },
      ])
    );
    await waitFor(() =>
      expect(screen.queryByText(WORKING)).not.toBeInTheDocument()
    );
  } finally {
    view.unmount();
  }
});

test("a generated image shows once, before the later steps and the answer", async () => {
  seedSessionAwaitingAnswer();
  const image = {
    file_id: "generated-1",
    url: "/api/chat/file/generated-1",
    revised_prompt: "An onyx stone",
  };
  const packets: Packet[] = [
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.IMAGE_GENERATION_TOOL_START },
    },
    {
      placement: { turn_index: 0 },
      obj: {
        type: PacketType.IMAGE_GENERATION_TOOL_DELTA,
        images: [image, image],
      },
    },
    { placement: { turn_index: 0 }, obj: { type: PacketType.SECTION_END } },
    {
      placement: { turn_index: 1 },
      obj: { type: PacketType.SEARCH_TOOL_START },
    },
    { placement: { turn_index: 1 }, obj: { type: PacketType.SECTION_END } },
    ...answerPackets.map((packet) => ({
      ...packet,
      placement: { turn_index: 2 },
    })),
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const answer = await screen.findByText("A quick answer.");
    const images = screen.getAllByRole("img", { name: "Chat attachment" });
    expect(images).toHaveLength(1);
    expect(images[0]).toHaveAttribute("src", image.url);
    expect(images[0]?.compareDocumentPosition(answer)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING
    );
  } finally {
    view.unmount();
  }
});

test("the text cursor hides while a visual draws and returns with text", async () => {
  seedSessionAwaitingAnswer();
  const drawing: Packet[] = [
    {
      placement: { turn_index: 1 },
      obj: {
        type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
        tool_type: "show_widget",
        tool_id: "call-1",
        argument_deltas: { title: "sales_chart", widget_code: "<p>Rev" },
      },
    },
  ];
  const lastAnchor = () =>
    Array.from(document.querySelectorAll("[data-response-cursor]"))
      .at(-1)
      ?.getAttribute("data-response-cursor");
  const message = (packets: Packet[]) => (
    <AgentMessage
      rawPackets={packets}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  const view = render(message(drawing));
  try {
    await screen.findByTestId("widget-card");
    expect(lastAnchor()).toBe("hidden");

    view.rerender(
      message([
        ...drawing,
        {
          placement: { turn_index: 1 },
          obj: {
            type: PacketType.SHOW_WIDGET_START,
            title: "sales_chart",
            widget_code: "<p>Revenue</p>",
            complete: true,
          },
        },
        { placement: { turn_index: 1 }, obj: { type: PacketType.SECTION_END } },
        {
          placement: { turn_index: 2 },
          obj: {
            type: PacketType.MESSAGE_START,
            id: "after",
            content: "",
            final_documents: null,
          },
        },
        {
          placement: { turn_index: 2 },
          obj: { type: PacketType.MESSAGE_DELTA, content: "Q4 leads." },
        },
      ])
    );
    await screen.findByText(/Q4 leads/);
    expect(lastAnchor()).not.toBe("hidden");
  } finally {
    view.unmount();
  }
});

test("a visual that streams shows no step line, only itself", async () => {
  seedSessionAwaitingAnswer();
  const packets: Packet[] = [
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.WIDGET_GUIDE_START, modules: ["chart"] },
    },
    { placement: { turn_index: 0 }, obj: { type: PacketType.SECTION_END } },
    {
      placement: { turn_index: 1 },
      obj: {
        type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
        tool_type: "show_widget",
        tool_id: "call-1",
        argument_deltas: { title: "sales_chart", widget_code: "<p>Rev" },
      },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const card = await screen.findByTestId("widget-card");
    expect(card).toHaveAttribute("data-state", "streaming");
    // Neither the visual nor the guide call has a step.
    expect(document.querySelector("[data-run-step-id]")).toBeNull();
  } finally {
    view.unmount();
  }
});

test("a refused visual shows its error step and no visual, as on replay", async () => {
  seedSessionAwaitingAnswer();
  const at = { turn_index: 1 };
  const packets: Packet[] = [
    {
      placement: at,
      obj: {
        type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
        tool_type: "show_widget",
        tool_id: "call-1",
        argument_deltas: { title: "Bad title", widget_code: "<p>Rev" },
      },
    },
    {
      placement: at,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "show_widget",
        display_name: "Visuals",
        tool_id: 7,
      },
    },
    {
      placement: at,
      obj: {
        type: PacketType.CUSTOM_TOOL_ARGS,
        tool_name: "show_widget",
        tool_args: { title: "Bad title" },
      },
    },
    {
      placement: at,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: "show_widget",
        response_type: "json",
        error: {
          is_auth_error: false,
          is_unreachable: false,
          status_code: null,
          message: "title must be a snake_case ID",
        },
      },
    },
    { placement: at, obj: { type: PacketType.SECTION_END } },
    ...answerPackets.map((packet) => ({
      ...packet,
      placement: { turn_index: 2 },
    })),
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    await screen.findByText("A quick answer.");
    expect(screen.queryByTestId("widget-card")).toBeNull();
    expect(document.querySelectorAll('[data-run-step-id^="1-"]')).toHaveLength(
      1
    );
    expect(screen.getByText("Failed")).toBeVisible();
  } finally {
    view.unmount();
  }
});

test("a visual has no step and sits between its introduction and the answer", async () => {
  seedSessionAwaitingAnswer();
  const text = (turn: number, content: string): Packet[] => [
    {
      placement: { turn_index: turn },
      obj: {
        type: PacketType.MESSAGE_START,
        id: `text-${turn}`,
        content: "",
        final_documents: null,
      },
    },
    {
      placement: { turn_index: turn },
      obj: { type: PacketType.MESSAGE_DELTA, content },
    },
    { placement: { turn_index: turn }, obj: { type: PacketType.SECTION_END } },
  ];
  const packets: Packet[] = [
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.WIDGET_GUIDE_START, modules: ["chart"] },
    },
    { placement: { turn_index: 0 }, obj: { type: PacketType.SECTION_END } },
    ...text(1, "Here is the revenue chart."),
    {
      placement: { turn_index: 2 },
      obj: {
        type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
        tool_type: "show_widget",
        tool_id: "call-1",
        argument_deltas: { title: "sales_chart", widget_code: "<svg>" },
      },
    },
    {
      placement: { turn_index: 2 },
      obj: {
        type: PacketType.SHOW_WIDGET_START,
        title: "sales_chart",
        widget_code: "<svg></svg>",
        complete: true,
      },
    },
    { placement: { turn_index: 2 }, obj: { type: PacketType.SECTION_END } },
    ...answerPackets.map((packet) => ({
      ...packet,
      placement: { turn_index: 3 },
    })),
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const answer = await screen.findByText("A quick answer.");
    const intro = screen.getByText("Here is the revenue chart.");
    const cards = screen.getAllByTestId("widget-card");
    expect(cards).toHaveLength(1);
    const card = cards[0]!;
    expect(card).toHaveAttribute("data-state", "complete");
    // Neither the guide call nor the visual has a step.
    expect(document.querySelector("[data-run-step-id]")).toBeNull();
    expect(screen.queryByText(/sales_chart/)).toBeNull();
    expect(intro.compareDocumentPosition(card)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING
    );
    expect(card.compareDocumentPosition(answer)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING
    );
  } finally {
    view.unmount();
  }
});

function generatedImageStep(turnIndex: number, fileId: string): Packet[] {
  return [
    {
      placement: { turn_index: turnIndex },
      obj: { type: PacketType.IMAGE_GENERATION_TOOL_START },
    },
    {
      placement: { turn_index: turnIndex },
      obj: {
        type: PacketType.IMAGE_GENERATION_TOOL_DELTA,
        images: [
          {
            file_id: fileId,
            url: `/api/chat/file/${fileId}`,
            revised_prompt: "An onyx stone",
          },
        ],
      },
    },
    {
      placement: { turn_index: turnIndex },
      obj: { type: PacketType.SECTION_END },
    },
  ];
}

test.each([
  {
    scenario: "cancellation without answer text",
    cancelled: true,
    repeated: false,
  },
  {
    scenario: "a second image generation step",
    cancelled: false,
    repeated: false,
  },
  {
    scenario: "the same image in a later generation step",
    cancelled: false,
    repeated: true,
  },
])(
  "retains generated images after $scenario",
  async ({ cancelled, repeated }) => {
    seedSessionAwaitingAnswer();
    const initialPackets = generatedImageStep(0, "first-image");
    const renderMessage = (packets: Packet[]) => (
      <AgentMessage
        rawPackets={packets}
        packetCount={packets.length}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        hideFooter
        disableTTS
      />
    );
    const view = render(renderMessage(initialPackets));
    try {
      expect(
        await screen.findByRole("img", { name: "Chat attachment" })
      ).toHaveAttribute("src", "/api/chat/file/first-image");
      const finalPackets: Packet[] = cancelled
        ? [
            ...initialPackets,
            {
              placement: { turn_index: 1 },
              obj: {
                type: PacketType.STOP,
                stop_reason: StopReason.USER_CANCELLED,
              },
            },
          ]
        : [
            ...initialPackets,
            ...generatedImageStep(1, repeated ? "first-image" : "second-image"),
            ...answerPackets.map((packet) => ({
              ...packet,
              placement: { turn_index: 2 },
            })),
          ];
      view.rerender(renderMessage(finalPackets));
      const images = await screen.findAllByRole("img", {
        name: "Chat attachment",
      });
      expect(images).toHaveLength(cancelled || repeated ? 1 : 2);
      expect(images[0]).toHaveAttribute("src", "/api/chat/file/first-image");
      if (cancelled) {
        expect(screen.queryByText("A quick answer.")).not.toBeInTheDocument();
      } else {
        if (!repeated) {
          expect(images[1]).toHaveAttribute(
            "src",
            "/api/chat/file/second-image"
          );
        }
        const answer = await screen.findByText("A quick answer.");
        for (const image of images) {
          expect(image.compareDocumentPosition(answer)).toBe(
            Node.DOCUMENT_POSITION_FOLLOWING
          );
        }
      }
    } finally {
      view.unmount();
    }
  }
);

test("the cursor hides while a step runs and returns between steps", () => {
  seedSessionAwaitingAnswer();
  const start: Packet = {
    placement: { turn_index: 0, tab_index: 0 },
    obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: true },
  };
  const end: Packet = {
    placement: { turn_index: 0, tab_index: 0 },
    obj: { type: PacketType.SECTION_END },
  };
  const renderMessage = (packets: Packet[]) => (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  const view = render(renderMessage([start]));
  const hidden = () =>
    view.container.querySelector("[data-cursor-hidden]") !== null;
  expect(hidden()).toBe(true);

  view.rerender(renderMessage([start, end]));
  expect(hidden()).toBe(false);

  // Answer text takes the cursor back from a step that never got its end
  // packet.
  const laterText: Packet = {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.MESSAGE_START,
      id: "later",
      content: "",
      final_documents: null,
    },
  };
  view.rerender(renderMessage([start, laterText]));
  expect(hidden()).toBe(false);

  const citation: Packet = {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.CITATION_INFO,
      citation_number: 1,
      document_id: "doc",
    },
  };
  view.rerender(renderMessage([start, laterText, citation]));
  expect(hidden()).toBe(false);

  view.rerender(
    renderMessage([
      start,
      end,
      ...answerPackets.map((packet) => ({
        ...packet,
        placement: { turn_index: 1 },
      })),
    ])
  );
  expect(hidden()).toBe(false);
});

test("generated images remain visible when another tool follows answer text", async () => {
  seedSessionAwaitingAnswer();
  const initialPackets = generatedImageStep(0, "retained-image");
  const renderMessage = (packets: Packet[]) => (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  const view = render(renderMessage(initialPackets));
  try {
    const image = await screen.findByRole("img", { name: "Chat attachment" });
    const withAnswer = [
      ...initialPackets,
      ...answerPackets.slice(0, 2).map((packet) => ({
        ...packet,
        placement: { turn_index: 1 },
      })),
    ];
    view.rerender(renderMessage(withAnswer));
    await screen.findByText("A quick answer.");
    expect(image).toBeVisible();

    const withLaterTool: Packet[] = [
      ...withAnswer,
      {
        placement: { turn_index: 2 },
        obj: { type: PacketType.SEARCH_TOOL_START },
      },
    ];
    view.rerender(renderMessage(withLaterTool));
    await waitFor(() => {
      expect(screen.getAllByRole("img", { name: "Chat attachment" })).toEqual([
        image,
      ]);
      expect(image).toBeVisible();
    });
  } finally {
    view.unmount();
  }
});

test("a research step shows each of its nested calls once", async () => {
  seedSessionAwaitingAnswer();
  const research = { turn_index: 0, tab_index: 0 };
  const call = (subTurnIndex: number) => ({
    ...research,
    sub_turn_index: subTurnIndex,
  });
  const packets: Packet[] = [
    {
      placement: research,
      obj: {
        type: PacketType.RESEARCH_AGENT_START,
        research_task: "Compare vendor pricing",
      },
    },
    {
      placement: call(1),
      obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: false },
    },
    {
      placement: call(0),
      obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: false },
    },
    {
      placement: call(0),
      obj: {
        type: PacketType.SEARCH_TOOL_QUERIES_DELTA,
        queries: ["first query"],
      },
    },
    {
      placement: call(1),
      obj: {
        type: PacketType.SEARCH_TOOL_QUERIES_DELTA,
        queries: ["second query"],
      },
    },
    { placement: call(0), obj: { type: PacketType.SECTION_END } },
    { placement: call(1), obj: { type: PacketType.SECTION_END } },
    { placement: research, obj: { type: PacketType.SECTION_END } },
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.MESSAGE_START,
        id: "answer",
        content: "",
        final_documents: null,
      },
    },
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: { type: PacketType.MESSAGE_DELTA, content: "Done." },
    },
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    await openRun();
    expect(await screen.findByText("Compare vendor pricing")).toBeVisible();
    const first = screen.getAllByText("first query");
    const second = screen.getAllByText("second query");
    expect(first).toHaveLength(1);
    expect(second).toHaveLength(1);
    expect(
      first[0]!.compareDocumentPosition(second[0]!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  } finally {
    view.unmount();
  }
});

test("copy preserves paragraph boundaries across an accepted user follow-up", async () => {
  seedSessionAwaitingAnswer();
  const user = setupUser();
  const answer = (turn_index: number, content: string): Packet[] => [
    {
      placement: { turn_index, tab_index: 0 },
      obj: {
        type: PacketType.MESSAGE_START,
        id: String(turn_index),
        final_documents: null,
        content,
      },
    },
    {
      placement: { turn_index, tab_index: 0 },
      obj: { type: PacketType.SECTION_END },
    },
  ];
  const packets: Packet[] = [
    ...answer(0, "First answer."),
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.USER_MESSAGE,
        id: "follow-up",
        message: "Please elaborate.",
        mentions: [],
      },
    },
    ...answer(2, "    print(42)"),
    {
      placement: { turn_index: 2, tab_index: 0 },
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
  render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      restoredPacketCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      disableTTS
    />
  );
  await user.click(await screen.findByTestId("AgentMessage/copy-button"));
  expect(await navigator.clipboard.readText()).toBe(
    "First answer.\n\n    print(42)"
  );
});

test("a tool step after an accepted user message follows that message", async () => {
  seedSessionAwaitingAnswer();
  const search = (turn_index: number, query: string): Packet[] => [
    {
      placement: { turn_index, tab_index: 0 },
      obj: { type: "search_tool_start", is_internet_search: false },
    },
    {
      placement: { turn_index, tab_index: 0 },
      obj: { type: "search_tool_queries_delta", queries: [query] },
    },
    { placement: { turn_index, tab_index: 0 }, obj: { type: "section_end" } },
  ];
  const packets: Packet[] = [
    ...search(0, "first query"),
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.USER_MESSAGE,
        id: "accepted",
        message: "Use the latest report",
        mentions: [],
      },
    },
    ...search(2, "second query"),
    ...answerPackets.map((packet) => ({
      ...packet,
      placement: { turn_index: 3, tab_index: 0 },
    })),
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const bubble = await screen.findByText("Use the latest report");
    expect(screen.queryByText("2 steps")).not.toBeInTheDocument();
    const timelines = screen.getAllByRole("button", {
      name: "Expand Searched internal documents",
    });
    expect(timelines).toHaveLength(2);
    expect(
      timelines[0]!.compareDocumentPosition(bubble) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      bubble.compareDocumentPosition(timelines[1]!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  } finally {
    view.unmount();
  }
});

const authError = (turn_index: number): Packet[] => [
  {
    placement: { turn_index, tab_index: 0 },
    obj: {
      type: PacketType.CUSTOM_TOOL_START,
      tool_name: "mcp__Api7__get_user",
      display_name: "Get user",
      tool_id: 7,
    },
  },
  {
    placement: { turn_index, tab_index: 0 },
    obj: {
      type: PacketType.CUSTOM_TOOL_DELTA,
      tool_name: "mcp__Api7__get_user",
      tool_id: 7,
      response_type: "text",
      error: {
        is_auth_error: true,
        is_unreachable: false,
        status_code: 401,
        message: "unauthorized",
      },
    },
  },
];
test("an auth error after an accepted user message shows its card without an answer", async () => {
  seedSessionAwaitingAnswer();
  const packets: Packet[] = [
    ...answerPackets.slice(0, 2),
    ...authError(1),
    {
      placement: { turn_index: 2, tab_index: 0 },
      obj: {
        type: PacketType.USER_MESSAGE,
        id: "accepted",
        message: "Try again",
        mentions: [],
      },
    },
    ...authError(3),
    {
      placement: { turn_index: 3, tab_index: 0 },
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    const bubble = await screen.findByText("Try again");
    const cards = await screen.findAllByText("Connect Get user");
    expect(cards).toHaveLength(2);
    expect(
      bubble.compareDocumentPosition(cards[1]!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  } finally {
    view.unmount();
  }
});

test("a card connected in place goes away", async () => {
  seedSessionAwaitingAnswer();
  const packets: Packet[] = [
    ...answerPackets.slice(0, 2),
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "mcp__Api7__get_user",
        display_name: "Get user",
        tool_id: 7,
      },
    },
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: "mcp__Api7__get_user",
        tool_id: 7,
        response_type: "text",
        error: {
          is_auth_error: true,
          is_unreachable: false,
          status_code: 401,
          message: "unauthorized",
        },
      },
    },
    {
      placement: { turn_index: 1, tab_index: 0 },
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
  const user = setupUser();
  const view = render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  try {
    await user.click(
      await screen.findByRole("button", { name: "Connect Get user" })
    );
    expect(
      screen.queryByRole("button", { name: "Connect Get user" })
    ).not.toBeInTheDocument();
  } finally {
    view.unmount();
  }
});

describe("published files", () => {
  const file = {
    file_id: "file-report",
    name: "report.md",
    title: "Q3 report",
    path: "/home/onyx/report.md",
    display_path: "report.md",
    size: 10,
    mime_type: "text/markdown",
    artifact_id: "artifact-report",
    version: 1,
    thumbnail_file_id: null,
    chat_id: null,
  };
  const publishStep: Packet[] = [
    {
      placement: { turn_index: 0 },
      obj: {
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: file.path, title: file.title }],
        description: null,
      },
    },
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.PUBLISH_FILES_END, files: [file], error: null },
    },
    { placement: { turn_index: 0 }, obj: { type: PacketType.SECTION_END } },
  ];
  const answer = answerPackets.map((packet) => ({
    ...packet,
    placement: { turn_index: 1 },
  }));

  function renderAnswer(packets: Packet[]) {
    return render(
      <AgentMessage
        rawPackets={packets}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        hideFooter
        disableTTS
      />
    );
  }

  test("show as cards after the answer, once the turn ends", async () => {
    seedSessionAwaitingAnswer();
    const view = renderAnswer([...publishStep, ...answer.slice(0, -1)]);
    try {
      await screen.findByText("A quick answer.");
      expect(
        screen.queryByRole("button", { name: "Preview report.md" })
      ).toBeNull();

      view.rerender(
        <AgentMessage
          rawPackets={[...publishStep, ...answer]}
          chatState={chatState}
          nodeId={NEW_ANSWER_NODE_ID}
          llmManager={null}
          hideFooter
          disableTTS
        />
      );
      const card = await screen.findByRole("button", {
        name: "Preview report.md",
      });
      expect(
        screen.getByText("A quick answer.").compareDocumentPosition(card)
      ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    } finally {
      view.unmount();
    }
  });

  test("a live run that folds into its run card still opens its file", async () => {
    seedSessionAwaitingAnswer();
    const searches: Packet[] = Array.from({ length: 6 }, (_, turn) => [
      {
        placement: { turn_index: turn },
        obj: { type: "search_tool_start", is_internet_search: false },
      },
      {
        placement: { turn_index: turn },
        obj: { type: PacketType.SECTION_END },
      },
    ]).flat() as Packet[];
    const publish = publishStep.map((packet) => ({
      ...packet,
      placement: { turn_index: 6 },
    }));
    const panel: PublishedFilesPanel = {
      chatId: SESSION_ID,
      openFile: jest.fn(),
      showFiles: jest.fn(),
      showDraft: jest.fn(() => true),
      settleDraft: jest.fn(),
      addFile: jest.fn(),
    };
    const answerFor = (packets: Packet[]) => (
      <PublishedFilesPanelContext.Provider value={panel}>
        <AgentMessage
          rawPackets={packets}
          chatState={chatState}
          nodeId={NEW_ANSWER_NODE_ID}
          llmManager={null}
          hideFooter
          disableTTS
        />
      </PublishedFilesPanelContext.Provider>
    );
    // A run that grows past its step cards folds into the run card
    const view = render(answerFor(searches.slice(0, 4)));
    try {
      view.rerender(answerFor(searches));
      view.rerender(answerFor([...searches, ...publish]));
      await waitFor(() => expect(panel.openFile).toHaveBeenCalledWith(file));
      expect(panel.addFile).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  });

  test("show as cards when the user stops the turn", async () => {
    seedSessionAwaitingAnswer();
    const view = renderAnswer([
      ...publishStep,
      {
        placement: { turn_index: 1 },
        obj: { type: PacketType.STOP, stop_reason: StopReason.USER_CANCELLED },
      },
    ]);
    try {
      expect(
        await screen.findByRole("button", { name: "Preview report.md" })
      ).toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });
});

test.each([
  { alwaysShowFooter: true, hidden: false },
  { alwaysShowFooter: false, hidden: true },
])(
  "alwaysShowFooter=$alwaysShowFooter: the time row is hidden until hover = $hidden",
  async ({ alwaysShowFooter, hidden }) => {
    seedSessionAwaitingAnswer();
    render(
      <AgentMessage
        rawPackets={answerPackets}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        timeSent="2026-01-01T12:00:00Z"
        hideFooter
        alwaysShowFooter={alwaysShowFooter}
        disableTTS
      />
    );
    const time = await screen.findByTestId("message-time");
    expect(time.closest("[data-hoverable-revealed]") === null).toBe(hidden);
  }
);

test("the time is the last item of an answer's footer, after Sources", async () => {
  seedSessionAwaitingAnswer();
  const document = {
    document_id: "doc-1",
    semantic_identifier: "Pricing decision",
    link: "",
    source_type: ValidSources.File,
    blurb: "",
    boost: 0,
    hidden: false,
    score: 1,
    chunk_ind: 0,
    match_highlights: [],
    metadata: {},
    updated_at: null,
    is_internet: false,
  };
  const packets: Packet[] = [
    {
      placement,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "answer",
        content: "",
        final_documents: [document],
      },
    },
    ...answerPackets.slice(1),
  ];
  render(
    <AgentMessage
      rawPackets={packets}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      timeSent="2026-01-01T12:00:00Z"
      disableTTS
    />
  );

  const sources = await screen.findByRole("button", { name: "Sources" });
  const time = screen.getByTestId("message-time");
  expect(
    sources.compareDocumentPosition(time) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    screen
      .getByTestId("AgentMessage/toolbar")
      .compareDocumentPosition(sources) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
});

test.each([
  { versions: [NEW_ANSWER_NODE_ID], switcher: false },
  { versions: [OLD_ANSWER_NODE_ID, NEW_ANSWER_NODE_ID], switcher: true },
])(
  "a response stopped before any text shows the version switch = $switcher, and no content actions",
  async ({ versions, switcher }) => {
    seedSessionAwaitingAnswer();
    render(
      <AgentMessage
        rawPackets={[
          {
            placement,
            obj: {
              type: PacketType.STOP,
              stop_reason: StopReason.USER_CANCELLED,
            },
          },
        ]}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        timeSent="2026-01-01T12:00:00Z"
        otherMessagesCanSwitchTo={versions}
        onMessageSelection={() => {}}
        alwaysShowFooter
        disableTTS
      />
    );
    await screen.findByTestId("message-time");
    expect(screen.queryByTestId("MessageSwitcher/container") !== null).toBe(
      switcher
    );
    expect(
      screen.queryByTestId("AgentMessage/copy-button")
    ).not.toBeInTheDocument();
  }
);

function streamingAnswer(packets: Packet[]) {
  return (
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      chatState={chatState}
      nodeId={NEW_ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
}

test("the waiting cursor has no entrance offset", () => {
  seedSessionAwaitingAnswer();
  const { container } = render(streamingAnswer([]));
  const slot = container.querySelector("[data-response-cursor='slot']");
  expect(slot?.closest("[data-presence-from]")).toHaveAttribute(
    "data-presence-from",
    "none"
  );
});

test("the cursor waits in the same slot until the first visible text", () => {
  seedSessionAwaitingAnswer();
  const view = render(streamingAnswer([]));
  const markers = () =>
    Array.from(
      view.container.querySelectorAll("[data-response-cursor]"),
      (marker) => marker.getAttribute("data-response-cursor")
    );
  expect(markers()).toEqual(["slot"]);
  const packets = answerPackets.slice(0, 1);
  view.rerender(streamingAnswer(packets));
  expect(markers()).toEqual(["slot"]);
  for (const content of ["  ", "[[1"]) {
    packets.push({
      placement,
      obj: { type: PacketType.MESSAGE_DELTA, content },
    });
    view.rerender(streamingAnswer(packets));
    expect(markers()).toEqual(["slot"]);
  }
  packets.push({
    placement,
    obj: {
      type: PacketType.MESSAGE_DELTA,
      content: "]](https://example.com) Answer",
    },
  });
  view.rerender(streamingAnswer(packets));
  expect(markers()).toEqual(["text"]);
});

test("an empty section releases its waiting slot when it ends", () => {
  seedSessionAwaitingAnswer();
  const packets = answerPackets.slice(0, 1);
  const view = render(streamingAnswer(packets));
  packets.push({ placement, obj: { type: PacketType.SECTION_END } });
  view.rerender(streamingAnswer(packets));
  expect(view.container.querySelector("[data-response-cursor]")).toBeNull();
});

test("a finished section keeps its slot until the typewriter shows buffered text", () => {
  jest.useFakeTimers();
  const matchMedia = window.matchMedia;
  window.matchMedia = (query) => ({ ...matchMedia(query), matches: false });
  seedSessionAwaitingAnswer();
  const view = render(streamingAnswer(answerPackets.slice(0, 1)));
  try {
    view.rerender(
      streamingAnswer([
        ...answerPackets.slice(0, 2),
        { placement, obj: { type: PacketType.SECTION_END } },
      ])
    );
    expect(
      view.container.querySelector("[data-response-cursor='slot']")
    ).toBeInTheDocument();
    act(() => jest.advanceTimersByTime(100));
    expect(
      view.container.querySelector("[data-response-cursor='text']")
    ).toBeInTheDocument();
  } finally {
    view.unmount();
    window.matchMedia = matchMedia;
    jest.useRealTimers();
  }
});

test("replay never changes the live drain flag, stops audio, or offers a connection", async () => {
  seedSessionAwaitingAnswer();
  const store = useChatSessionStore.getState();
  store.setIsStreamDraining(SESSION_ID, true);
  mockStopTTS.mockClear();
  const replay = (packets: Packet[]) => (
    <AgentMessage
      rawPackets={packets}
      nodeId={-1}
      chatState={{ agent, isReplay: true }}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
  const view = render(replay(answerPackets.slice(0, 2)));
  await screen.findByText("A quick answer.");
  view.rerender(
    replay([
      ...answerPackets.slice(0, 2),
      ...authError(1),
      {
        placement: { turn_index: 1 },
        obj: { type: PacketType.STOP, stop_reason: StopReason.USER_CANCELLED },
      },
    ])
  );
  await act(async () => {});
  expect(screen.queryByText("Connect Get user")).not.toBeInTheDocument();
  view.unmount();
  expect(mockStopTTS).not.toHaveBeenCalled();
  expect(
    useChatSessionStore.getState().sessions.get(SESSION_ID)?.isStreamDraining
  ).toBe(true);
});

describe("context compaction", () => {
  const label = en.chat.messages.agentMessage.contextCompacted.text;

  function renderCompaction(packets: Packet[], contextCompacted?: boolean) {
    return render(
      <AgentMessage
        rawPackets={packets}
        packetCount={packets.length}
        chatState={chatState}
        nodeId={NEW_ANSWER_NODE_ID}
        llmManager={null}
        hideFooter
        disableTTS
        contextCompacted={contextCompacted}
      />
    );
  }

  test("a live compaction shows the divider after the answer", async () => {
    seedSessionAwaitingAnswer();
    const compaction: Packet = {
      placement,
      obj: { type: PacketType.CONTEXT_COMPACTION },
    };
    const view = renderCompaction([
      answerPackets[0]!,
      compaction,
      ...answerPackets.slice(1),
    ]);
    try {
      const divider = await screen.findByRole("separator", { name: label });
      expect(
        screen.getByText("A quick answer.").compareDocumentPosition(divider)
      ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    } finally {
      view.unmount();
    }
  });

  test("a saved compaction shows the same divider", async () => {
    seedSessionAwaitingAnswer();
    const view = renderCompaction(answerPackets, true);
    try {
      await screen.findByText("A quick answer.");
      expect(screen.getByRole("separator", { name: label })).toBeTruthy();
    } finally {
      view.unmount();
    }
  });

  test("an answer that did not compact shows no divider", async () => {
    seedSessionAwaitingAnswer();
    const view = renderCompaction(answerPackets);
    try {
      await screen.findByText("A quick answer.");
      expect(screen.queryByRole("separator", { name: label })).toBeNull();
    } finally {
      view.unmount();
    }
  });
});
