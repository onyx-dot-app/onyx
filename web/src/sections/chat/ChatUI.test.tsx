import { useSWRConfig, type ScopedMutator } from "swr";
import { act, render, screen, waitFor, within } from "@tests/setup/test-utils";
import { DevChatTools } from "@/sections/dev/DevChatTools";
import { ChatToolsSlot } from "@/sections/dev/DevMode";
import ChatUI, {
  type ChatUIProps,
  type ChatViewSource,
} from "@/sections/chat/ChatUI";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import { processRawChatHistory } from "@/app/app/services/lib";
import { preserveFailedMessages } from "@/lib/chat/settleChatSession";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import type { BackendMessage, Message } from "@/app/app/types";
import type { ChatSessionStatus } from "@/lib/chat/types";
import { PacketType, type Packet } from "@/app/app/services/streamingModels";
import { SWR_KEYS } from "@/lib/swr-keys";
import { mockFetch } from "@tests/setup/integrationTestUtils";

let mockSpeech: Partial<
  ReturnType<typeof import("@/providers/VoiceModeProvider").useVoiceMode>
> = {};
jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    resetTTS: jest.fn(),
    streamTTS: jest.fn(),
    stopTTS: jest.fn(),
    revealedCharCount: 0,
    autoPlayback: false,
    isAudioSyncActive: false,
    activeMessageNodeId: null,
    isAwaitingAutoPlaybackStart: false,
    ...mockSpeech,
  }),
}));

const props: ChatUIProps = {
  activeAgent: {
    id: 0,
    name: "Assistant",
    description: "",
    tools: [],
    starter_messages: null,
    document_sets: [],
    is_public: true,
    display_priority: null,
    installation_policy: "AVAILABLE",
    builtin_persona: false,
    owner: null,
    owner_group: null,
    user_permission: null,
  },
  llmManager: {
    currentLlm: { name: "provider", provider: "openai", modelName: "test" },
    updateCurrentLlm: jest.fn(),
    temperature: 0,
    updateTemperature: jest.fn(),
    temperatureExplicitlySet: false,
    reasoningEffort: null,
    updateReasoningEffort: jest.fn(),
    hasBoundSession: true,
    persistOverrides: jest.fn(async () => {}),
    updateModelOverrideBasedOnChatSession: jest.fn(),
    imageFilesPresent: false,
    updateImageFilesPresent: jest.fn(),
    activeAgent: null,
    maxTemperature: 2,
    hasTemperatureOverride: false,
    llmProviders: [],
    modelPaging: {
      hasMore: false,
      isLoading: false,
      loadMore: jest.fn(async () => false),
      search: jest.fn(async () => false),
      searchHasMore: false,
      loadMoreSearch: jest.fn(async () => {}),
    },
    isLoadingProviders: false,
    hasAnyProvider: false,
  },
  setPresentingDocument: jest.fn(),
  onMessageSelection: jest.fn(),
  stopGenerating: jest.fn(),
  onSubmit: jest.fn(async () => {}),
  onResubmit: jest.fn(),
};

const question: Message = {
  nodeId: 1,
  messageId: 1,
  type: "user",
  message: "hi",
  files: [],
  toolCall: null,
  packets: [],
  parentNodeId: null,
  childrenNodeIds: [2],
  latestChildNodeId: 2,
};
const failed: Message = {
  nodeId: 2,
  messageId: 2,
  type: "error",
  message: "Partial answer",
  errorMessage: "Provider declined the request",
  errorCode: "MODEL_REFUSAL",
  isRetryable: false,
  files: [],
  toolCall: null,
  parentNodeId: 1,
  packets: [
    {
      placement: { turn_index: 0 },
      obj: {
        type: "message_start",
        id: "answer",
        content: "",
        final_documents: null,
      },
    },
    {
      placement: { turn_index: 0 },
      obj: { type: "message_delta", content: "Partial answer" },
    },
    { placement: { turn_index: 0 }, obj: { type: "stop" } },
  ],
};
const saved: BackendMessage = {
  message_id: 2,
  message_type: "assistant",
  research_type: null,
  parent_message: 1,
  latest_child_message: null,
  message: "Partial answer",
  rephrased_query: null,
  context_docs: null,
  time_sent: "2026-10-27T00:00:00Z",
  overridden_model: "test",
  alternate_assistant_id: null,
  chat_session_id: "session",
  citations: null,
  files: [],
  tool_call: null,
  current_feedback: null,
  sub_questions: [],
  comments: null,
  parentMessageId: null,
  refined_answer_improvement: null,
  is_agentic: null,
  preferred_response_id: null,
  model_display_name: "Test model",
  is_multi_model_response: false,
  error: "Provider declined the request",
  error_info: {
    error: "Provider declined the request",
    error_code: "MODEL_REFUSAL",
    is_retryable: false,
    stack_trace: "",
  },
};

const IDLE_STATUS: ChatSessionStatus = {
  is_processing: false,
  current_stream: null,
  has_active_subagents: false,
  has_startable_input: false,
  latest_response_id: null,
  latest_response_status: null,
  approvals_version: "",
};

let fetchMock: jest.SpyInstance;

afterEach(() => fetchMock.mockRestore());

beforeEach(() => {
  fetchMock = mockFetch({
    [SWR_KEYS.llmProviders]: {
      providers: [],
      default_text: null,
      default_vision: null,
      default_search_selection: null,
      default_chat_naming: null,
    },
    [SWR_KEYS.voiceStatus]: { stt_enabled: false, tts_enabled: false },
  });
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
  const store = useChatSessionStore.getState();
  store.createSession("session", {
    chatState: "input",
    messageTree: new Map([
      [1, question],
      [2, failed],
    ]),
  });
  store.setCurrentSession("session");
});

test.each([true, false])(
  "a single-model failure survives refetch and reload (structured: %s)",
  async (structured) => {
    const view = render(<ChatUI {...props} />);
    await act(async () => {});
    expect(screen.getAllByText("Provider declined the request")).toHaveLength(
      1
    );
    // The error cannot be retried, so the partial text's toolbar has no
    // Regenerate.
    expect(screen.queryByTestId("AgentMessage/regenerate")).toBeNull();
    const restored = processRawChatHistory(
      [{ ...saved, error_info: structured ? saved.error_info : undefined }],
      [failed.packets]
    );
    restored.set(1, question);
    const local = useChatSessionStore
      .getState()
      .sessions.get("session")!.messageTree;
    act(() =>
      useChatSessionStore.getState().updateSessionData("session", {
        messageTree: preserveFailedMessages(restored, local),
      })
    );
    expect(screen.getAllByText("Provider declined the request")).toHaveLength(
      1
    );
    expect(screen.getByText("Partial answer")).toBeInTheDocument();
    if (structured)
      expect(
        screen.queryByRole("button", { name: /retry/i })
      ).not.toBeInTheDocument();
    view.unmount();
    render(<ChatUI {...props} />);
    await act(async () => {});
    expect(screen.getAllByText("Provider declined the request")).toHaveLength(
      1
    );
  }
);

test("multi-model panels render a failed response once with its partial output", () => {
  const second = {
    ...failed,
    nodeId: 3,
    messageId: 3,
    modelDisplayName: "Other model",
    isMultiModelResponse: true,
    errorMessage: "Other failure",
  };
  useChatSessionStore.getState().updateSessionData("session", {
    messageTree: new Map<number, Message>([
      [1, { ...question, childrenNodeIds: [2, 3], latestChildNodeId: 3 }],
      [
        2,
        {
          ...failed,
          modelDisplayName: "Test model",
          isMultiModelResponse: true,
        },
      ],
      [3, second],
    ]),
  });
  render(<ChatUI {...props} />);
  expect(screen.getAllByText("Provider declined the request")).toHaveLength(1);
  expect(screen.getAllByText("Other failure")).toHaveLength(1);
  expect(screen.getAllByText("Partial answer")).toHaveLength(2);
});

test("an earlier response error remains visible after another question", async () => {
  useChatSessionStore.getState().updateSessionData("session", {
    messageTree: new Map([
      [1, question],
      [2, { ...failed, latestChildNodeId: 3, childrenNodeIds: [3] }],
      [
        3,
        {
          ...question,
          nodeId: 3,
          messageId: 3,
          parentNodeId: 2,
          latestChildNodeId: null,
          childrenNodeIds: [],
        },
      ],
    ]),
  });
  render(<ChatUI {...props} />);
  await act(async () => {});
  expect(screen.getByText("Provider declined the request")).toBeInTheDocument();
});

test.each([false, true])(
  "an earlier answer that lost its connection does not reconnect while a later one streams (multi-model: %s)",
  async (multiModel) => {
    const lost: Message = {
      ...failed,
      errorMessage: "Failed to fetch",
      streamLost: true,
      isMultiModelResponse: multiModel,
      modelDisplayName: "Test model",
    };
    const sibling = { ...lost, nodeId: 3, messageId: 3 };
    const answers = multiModel ? [lost, sibling] : [lost];
    const last = answers.at(-1)!.nodeId;
    const tree = new Map<number, Message>([
      [
        1,
        {
          ...question,
          childrenNodeIds: answers.map(({ nodeId }) => nodeId),
          latestChildNodeId: last,
        },
      ],
      ...answers.map((answer): [number, Message] => [answer.nodeId, answer]),
    ]);
    const store = useChatSessionStore.getState();
    store.updateSessionData("session", {
      chatState: "streaming",
      messageTree: tree,
    });
    render(<ChatUI {...props} />);
    await act(async () => {});
    expect(screen.getAllByText("Reconnecting…")).toHaveLength(answers.length);

    const next = new Map(tree);
    next.set(last, {
      ...tree.get(last)!,
      childrenNodeIds: [4],
      latestChildNodeId: 4,
    });
    next.set(4, {
      ...question,
      nodeId: 4,
      messageId: 4,
      parentNodeId: last,
      childrenNodeIds: [],
      latestChildNodeId: null,
    });
    await act(async () => store.updateSessionMessageTree("session", next));
    expect(screen.queryByText("Reconnecting…")).not.toBeInTheDocument();
    expect(screen.getAllByText("Failed to fetch")).toHaveLength(answers.length);
  }
);

test("a session-load failure is visible alongside an existing response error", async () => {
  useChatSessionStore
    .getState()
    .setUncaughtError("session", { error: "Could not load this session" });
  render(<ChatUI {...props} />);
  await act(async () => {});
  expect(screen.getByText("Provider declined the request")).toBeInTheDocument();
  expect(screen.getByText("Could not load this session")).toBeInTheDocument();
});

test("a failed response keeps partial text and ends search activity", async () => {
  const packets: Packet[] = [
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "search_tool_start", is_internet_search: false },
    },
    {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "search_tool_queries_delta", queries: ["company policy"] },
    },
  ];
  const streaming: Message = {
    ...failed,
    type: "assistant",
    errorMessage: undefined,
    is_generating: true,
    packets,
    packetCount: packets.length,
  };
  useChatSessionStore.getState().updateSessionData("session", {
    chatState: "streaming",
    messageTree: new Map([
      [1, question],
      [2, streaming],
    ]),
  });
  render(<ChatUI {...props} />);
  expect(
    await screen.findAllByText("Searching internal documents...")
  ).not.toHaveLength(0);

  const finishedPackets: Packet[] = [
    ...packets,
    ...failed.packets.map((packet) => ({
      ...packet,
      placement: { turn_index: 1 },
    })),
  ];
  act(() =>
    useChatSessionStore.getState().updateSessionData("session", {
      messageTree: new Map([
        [1, question],
        [
          2,
          {
            ...failed,
            is_generating: false,
            packets: finishedPackets,
            packetCount: finishedPackets.length,
          },
        ],
      ]),
    })
  );
  expect(
    await screen.findByText("Provider declined the request")
  ).toBeInTheDocument();
  expect(await screen.findByText("Partial answer")).toBeInTheDocument();
  await waitFor(() => {
    expect(
      screen.queryByText("Searching internal documents...")
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("onyx-ai-message")).toBeInTheDocument();
  });
});

test.each([
  ["a retryable failure", {}, true],
  ["a rate-limited failure", { errorCode: "RATE_LIMITED" }, false],
])(
  "the partial text of %s offers Regenerate as Retry does",
  async (_name, error, offered) => {
    act(() =>
      useChatSessionStore.getState().updateSessionData("session", {
        messageTree: new Map([
          [1, question],
          [2, { ...failed, isRetryable: true, ...error }],
        ]),
      })
    );
    render(<ChatUI {...props} />);
    await act(async () => {});
    expect(screen.queryAllByTestId("AgentMessage/regenerate")).toHaveLength(
      offered ? 1 : 0
    );
  }
);

test("an earlier failed response offers no Regenerate", async () => {
  act(() =>
    useChatSessionStore.getState().updateSessionData("session", {
      messageTree: new Map<number, Message>([
        [1, question],
        [
          2,
          {
            ...failed,
            isRetryable: true,
            childrenNodeIds: [3],
            latestChildNodeId: 3,
          },
        ],
        [
          3,
          {
            ...question,
            nodeId: 3,
            messageId: 3,
            parentNodeId: 2,
            childrenNodeIds: [],
            latestChildNodeId: null,
          },
        ],
      ]),
    })
  );
  render(<ChatUI {...props} />);
  await act(async () => {});
  expect(screen.queryByTestId("AgentMessage/regenerate")).toBeNull();
});

test("readiness errors do not offer regeneration before input is available", async () => {
  useChatSessionStore.getState().updateSessionData("session", {
    chatState: "unconfirmed",
    uncaughtError: { error: "Could not confirm readiness" },
  });
  render(<ChatUI {...props} />);
  await act(async () => {});
  expect(
    screen.queryByRole("button", { name: /regenerate|retry/i })
  ).not.toBeInTheDocument();
});

test.each([false, true])(
  "accepted instructions remain visible after loading a response (multi-model: %s)",
  async (multiModel) => {
    const restored = processRawChatHistory(
      [{ ...saved, is_multi_model_response: multiModel }],
      [
        [
          {
            placement: { turn_index: 0 },
            obj: {
              type: "message_start",
              id: "earlier",
              final_documents: [],
              content: "Earlier answer",
            },
          },
          { placement: { turn_index: 0 }, obj: { type: "section_end" } },
          {
            placement: { turn_index: 1 },
            obj: {
              type: "user_message",
              id: "instruction",
              message: "Use the latest report",
              mentions: [],
            },
          },
          {
            placement: { turn_index: 2 },
            obj: {
              type: "message_start",
              id: "later",
              final_documents: [],
              content: "Later answer",
            },
          },
          { placement: { turn_index: 2 }, obj: { type: "section_end" } },
          { placement: { turn_index: 0 }, obj: { type: "stop" } },
        ],
      ]
    );
    restored.set(
      1,
      multiModel ? { ...question, childrenNodeIds: [2, 3] } : question
    );
    if (multiModel) {
      restored.set(3, {
        ...failed,
        nodeId: 3,
        messageId: 3,
        modelDisplayName: "Other model",
        isMultiModelResponse: true,
      });
    }
    useChatSessionStore
      .getState()
      .updateSessionMessageTree("session", restored);
    const view = render(<ChatUI {...props} />);
    await act(async () => {});
    expect(
      screen.queryByText("Sent during this response")
    ).not.toBeInTheDocument();
    const input = await screen.findByText("Use the latest report");
    // The comparison case renders both answers as panels.
    expect(screen.queryAllByText("Other model").length > 0).toBe(multiModel);
    expect(
      screen.getByText("Earlier answer").compareDocumentPosition(input) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      input.compareDocumentPosition(screen.getByText("Later answer")) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(screen.getAllByText("Use the latest report")).toHaveLength(1);
    view.unmount();
    render(<ChatUI {...props} />);
    await act(async () => {});
    expect(screen.getAllByText("Use the latest report")).toHaveLength(1);
  }
);

test("accepting an instruction reveals preceding text before its user bubble", () => {
  const matchMedia = window.matchMedia;
  window.matchMedia = (query) => ({ ...matchMedia(query), matches: false });
  const animation = jest
    .spyOn(window, "requestAnimationFrame")
    .mockImplementation(() => 1);
  const packets: Packet[] = [
    {
      placement: { turn_index: 0 },
      obj: {
        type: "message_start",
        id: "earlier",
        content: "",
        final_documents: [],
      },
    },
  ];
  const response: Message = {
    ...failed,
    type: "assistant",
    message: "",
    packets,
    packetCount: packets.length,
  };
  const publish = () =>
    useChatSessionStore.getState().updateSessionData("session", {
      chatState: "streaming",
      messageTree: new Map([
        [1, question],
        [2, { ...response, packetCount: packets.length }],
      ]),
    });
  publish();
  const view = render(<ChatUI {...props} />);
  try {
    act(() => {
      packets.push({
        placement: { turn_index: 0 },
        obj: { type: "message_delta", content: "The complete earlier answer" },
      });
      packets.push({
        placement: { turn_index: 0 },
        obj: { type: "section_end" },
      });
      publish();
    });
    expect(
      screen.queryByText("The complete earlier answer")
    ).not.toBeInTheDocument();
    act(() => {
      packets.push({
        placement: { turn_index: 1 },
        obj: {
          type: "user_message",
          id: "instruction",
          message: "Use the latest report",
          mentions: [],
        },
      });
      publish();
    });
    const input = screen.getByText("Use the latest report");
    expect(
      screen
        .getByText("The complete earlier answer")
        .compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  } finally {
    view.unmount();
    animation.mockRestore();
    window.matchMedia = matchMedia;
  }
});

test("an automatic follow-up continues the turn: no user bubble, and one row of actions", async () => {
  const answer = (id: string, content: string): Packet[] => [
    {
      placement: { turn_index: 0 },
      obj: { type: "message_start", id, final_documents: [], content },
    },
    { placement: { turn_index: 0 }, obj: { type: "section_end" } },
    { placement: { turn_index: 0 }, obj: { type: "stop" } },
  ];
  const response: BackendMessage = {
    ...saved,
    error: null,
    error_info: null,
  };
  const tree = processRawChatHistory(
    [
      {
        ...response,
        message_id: 1,
        message_type: "user",
        parent_message: null,
        latest_child_message: 2,
        message: "hi",
      },
      { ...response, latest_child_message: 3, message: "Earlier answer" },
      {
        ...response,
        message_id: 3,
        message_type: "agent_results",
        parent_message: 2,
        latest_child_message: 4,
        message: "",
      },
      {
        ...response,
        message_id: 4,
        parent_message: 3,
        message: "Follow-up answer",
      },
    ],
    [
      answer("earlier", "Earlier answer"),
      answer("follow-up", "Follow-up answer"),
    ]
  );
  useChatSessionStore.getState().updateSessionMessageTree("session", tree);
  render(<ChatUI {...props} />);
  await act(async () => {});

  expect(screen.getAllByTestId("human-message-bubble")).toHaveLength(1);
  expect(screen.queryByText("Subagent results received")).toBeNull();
  expect(
    screen
      .getByText("Earlier answer")
      .compareDocumentPosition(screen.getByText("Follow-up answer")) &
      Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(screen.getAllByTestId("AgentMessage/toolbar")).toHaveLength(1);
  expect(screen.queryByTestId("AgentMessage/regenerate")).toBeNull();
  const followUp = screen
    .getByText("Follow-up answer")
    .closest<HTMLElement>('[data-testid="onyx-ai-message"]');
  if (!followUp) throw new Error("Follow-up answer is missing");
  expect(within(followUp).getByTestId("AgentMessage/toolbar")).toBeVisible();
  expect(within(followUp).getByText("test")).toBeVisible();
});

test("only the latest answer shows its actions without hover", async () => {
  const answer = (id: string, content: string): Packet[] => [
    {
      placement: { turn_index: 0 },
      obj: { type: "message_start", id, final_documents: [], content },
    },
    { placement: { turn_index: 0 }, obj: { type: "section_end" } },
    { placement: { turn_index: 0 }, obj: { type: "stop" } },
  ];
  const response: BackendMessage = { ...saved, error: null, error_info: null };
  const user = (message_id: number, parent: number | null) => ({
    ...response,
    message_id,
    message_type: "user" as const,
    parent_message: parent,
    latest_child_message: message_id + 1,
    message: "hi",
  });
  const tree = processRawChatHistory(
    [
      user(1, null),
      { ...response, latest_child_message: 3, message: "Earlier answer" },
      user(3, 2),
      {
        ...response,
        message_id: 4,
        parent_message: 3,
        message: "Latest answer",
      },
    ],
    [answer("earlier", "Earlier answer"), answer("latest", "Latest answer")]
  );
  useChatSessionStore.getState().updateSessionMessageTree("session", tree);
  render(<ChatUI {...props} />);
  await act(async () => {});

  const toolbarOf = (text: string) =>
    within(
      screen
        .getByText(text)
        .closest<HTMLElement>('[data-testid="onyx-ai-message"]')!
    ).getByTestId("AgentMessage/toolbar");
  expect(
    toolbarOf("Earlier answer").closest("[data-hoverable-revealed]")
  ).toBeNull();
  expect(
    toolbarOf("Latest answer").closest("[data-hoverable-revealed]")
  ).not.toBeNull();
});

test.each([
  { turn: "latest", followed: false, shown: true },
  { turn: "earlier", followed: true, shown: false },
])(
  "the $turn multi-model turn shows its actions without hover: $shown",
  async ({ followed, shown }) => {
    const answer = (
      nodeId: number,
      parentNodeId: number,
      text: string,
      modelDisplayName?: string
    ): Message => ({
      nodeId,
      messageId: nodeId,
      type: "assistant",
      message: text,
      files: [],
      toolCall: null,
      parentNodeId,
      modelDisplayName,
      isMultiModelResponse: modelDisplayName !== undefined,
      timeSent: "2026-10-27T00:00:00Z",
      packets: [
        {
          placement: { turn_index: 0 },
          obj: {
            type: "message_start",
            id: `answer-${nodeId}`,
            final_documents: [],
            content: text,
          },
        },
        { placement: { turn_index: 0 }, obj: { type: "section_end" } },
        { placement: { turn_index: 0 }, obj: { type: "stop" } },
      ],
    });
    const tree = new Map<number, Message>([
      [1, { ...question, childrenNodeIds: [2, 3], latestChildNodeId: 3 }],
      [2, answer(2, 1, "Answer A", "Model A")],
      [3, answer(3, 1, "Answer B", "Model B")],
    ]);
    if (followed) {
      tree.set(3, {
        ...tree.get(3)!,
        childrenNodeIds: [4],
        latestChildNodeId: 4,
      });
      tree.set(4, {
        ...question,
        nodeId: 4,
        messageId: 4,
        parentNodeId: 3,
        childrenNodeIds: [5],
        latestChildNodeId: 5,
      });
      tree.set(5, answer(5, 4, "Answer C"));
    }
    useChatSessionStore
      .getState()
      .updateSessionData("session", { messageTree: tree });
    render(<ChatUI {...props} />);
    await act(async () => {});

    for (const text of ["Answer A", "Answer B"]) {
      const time = within(
        screen
          .getByText(text)
          .closest<HTMLElement>('[data-testid="onyx-ai-message"]')!
      ).getByTestId("message-time");
      expect(time.closest("[data-hoverable-revealed]") !== null).toBe(shown);
    }
  }
);

// A saved answer names its model, regenerated or not.
const savedAnswer = (
  nodeId: number,
  text: string,
  modelDisplayName: string,
  isMultiModelResponse: boolean
): Message => ({
  nodeId,
  messageId: nodeId,
  type: "assistant",
  message: text,
  files: [],
  toolCall: null,
  parentNodeId: 1,
  modelDisplayName,
  isMultiModelResponse,
  packets: [
    {
      placement: { turn_index: 0 },
      obj: {
        type: "message_start",
        id: `answer-${nodeId}`,
        final_documents: [],
        content: text,
      },
    },
    { placement: { turn_index: 0 }, obj: { type: "section_end" } },
    { placement: { turn_index: 0 }, obj: { type: "stop" } },
  ],
});

test("reloaded regenerations show as versions of one answer", async () => {
  useChatSessionStore.getState().updateSessionData("session", {
    messageTree: new Map<number, Message>([
      [1, { ...question, childrenNodeIds: [2, 3], latestChildNodeId: 3 }],
      [2, savedAnswer(2, "First version", "Test model", false)],
      [3, savedAnswer(3, "Second version", "Test model", false)],
    ]),
  });
  render(<ChatUI {...props} />);
  await act(async () => {});

  const answer = screen.getByTestId("onyx-ai-message");
  expect(screen.getAllByTestId("onyx-ai-message")).toHaveLength(1);
  expect(screen.getByText("Second version")).toBeVisible();
  expect(screen.queryByText("First version")).toBeNull();
  expect(
    within(answer).getByTestId("MessageSwitcher/container")
  ).toHaveTextContent("2/2");
  expect(within(answer).getByTestId("AgentMessage/regenerate")).toBeTruthy();
});

test("multi-model panels offer no regenerate; a single answer does", async () => {
  const answer = (
    nodeId: number,
    parentNodeId: number,
    text: string,
    modelDisplayName?: string
  ): Message => ({
    nodeId,
    messageId: nodeId,
    type: "assistant",
    message: text,
    files: [],
    toolCall: null,
    parentNodeId,
    modelDisplayName,
    isMultiModelResponse: modelDisplayName !== undefined,
    packets: [
      {
        placement: { turn_index: 0 },
        obj: {
          type: "message_start",
          id: `answer-${nodeId}`,
          final_documents: [],
          content: text,
        },
      },
      { placement: { turn_index: 0 }, obj: { type: "section_end" } },
      { placement: { turn_index: 0 }, obj: { type: "stop" } },
    ],
  });
  const tree = new Map<number, Message>([
    [1, { ...question, childrenNodeIds: [2, 3], latestChildNodeId: 3 }],
    [2, answer(2, 1, "Answer A", "Model A")],
    [
      3,
      {
        ...answer(3, 1, "Answer B", "Model B"),
        childrenNodeIds: [4],
        latestChildNodeId: 4,
      },
    ],
    [
      4,
      {
        ...question,
        nodeId: 4,
        messageId: 4,
        parentNodeId: 3,
        childrenNodeIds: [5],
        latestChildNodeId: 5,
      },
    ],
    [5, answer(5, 4, "Answer C")],
  ]);
  useChatSessionStore
    .getState()
    .updateSessionData("session", { messageTree: tree });
  render(<ChatUI {...props} />);
  await act(async () => {});

  const answerOf = (text: string) =>
    screen
      .getByText(text)
      .closest<HTMLElement>('[data-testid="onyx-ai-message"]')!;
  for (const text of ["Answer A", "Answer B"]) {
    expect(
      within(answerOf(text)).getByTestId("AgentMessage/toolbar")
    ).toBeTruthy();
    expect(
      within(answerOf(text)).queryByTestId("AgentMessage/regenerate")
    ).toBeNull();
  }
  expect(
    within(answerOf("Answer C")).getByTestId("AgentMessage/regenerate")
  ).toBeTruthy();
});

test("a regeneration under a multi-model turn shows as another panel", async () => {
  useChatSessionStore.getState().updateSessionData("session", {
    messageTree: new Map<number, Message>([
      [1, { ...question, childrenNodeIds: [2, 3, 4], latestChildNodeId: 4 }],
      [2, savedAnswer(2, "First answer", "Test model", true)],
      [3, savedAnswer(3, "Other answer", "Other model", true)],
      [4, savedAnswer(4, "Regenerated answer", "Test model", false)],
    ]),
  });
  render(<ChatUI {...props} />);
  await act(async () => {});

  expect(screen.getByText("First answer")).toBeVisible();
  expect(screen.getByText("Other answer")).toBeVisible();
  expect(screen.getByText("Regenerated answer")).toBeVisible();
});

test("a sent message offers Edit only while the chat is idle", async () => {
  render(<ChatUI {...props} onEditMessage={jest.fn()} />);
  await act(async () => {});
  expect(screen.getByTestId("HumanMessage/edit-button")).toBeInTheDocument();

  act(() =>
    useChatSessionStore.getState().updateChatState("session", "streaming")
  );

  expect(
    screen.queryByTestId("HumanMessage/edit-button")
  ).not.toBeInTheDocument();
});

test.each([
  {
    label: "queued follow-up input",
    status: { has_startable_input: true },
    showFooter: false,
  },
  {
    label: "server processing",
    status: { is_processing: true },
    showFooter: false,
  },
  {
    label: "background agents",
    status: { has_active_subagents: true },
    showFooter: true,
  },
])(
  "the latest answer handles session status with $label",
  async ({ status, showFooter }) => {
    let currentStatus: ChatSessionStatus = { ...IDLE_STATUS, ...status };
    fetchMock.mockRestore();
    fetchMock = mockFetch({
      [SWR_KEYS.llmProviders]: {
        providers: [],
        default_text: null,
        default_vision: null,
        default_search_selection: null,
        default_chat_naming: null,
      },
      [SWR_KEYS.voiceStatus]: { stt_enabled: false, tts_enabled: false },
      [SWR_KEYS.chatSessionStatus("session")]: () => currentStatus,
    });

    const tree = new Map<number, Message>([
      [1, { ...question, childrenNodeIds: [2], latestChildNodeId: 2 }],
      [
        2,
        {
          ...savedAnswer(2, "Earlier answer", "Test model", false),
          timeSent: "2026-10-27T00:00:00Z",
          childrenNodeIds: [3],
          latestChildNodeId: 3,
        },
      ],
      [
        3,
        {
          ...question,
          nodeId: 3,
          messageId: 3,
          parentNodeId: 2,
          childrenNodeIds: [4],
          latestChildNodeId: 4,
        },
      ],
      [
        4,
        {
          ...savedAnswer(4, "Latest answer", "Test model", false),
          parentNodeId: 3,
          timeSent: "2026-10-27T00:01:00Z",
        },
      ],
    ]);
    useChatSessionStore
      .getState()
      .updateSessionData("session", { messageTree: tree });

    let mutate: ScopedMutator | undefined;
    function Harness() {
      mutate = useSWRConfig().mutate;
      return <ChatUI {...props} />;
    }
    render(<Harness />);

    const answerOf = (text: string) =>
      screen
        .getByText(text)
        .closest<HTMLElement>('[data-testid="onyx-ai-message"]')!;

    await act(async () => {
      await mutate?.(SWR_KEYS.chatSessionStatus("session"));
    });
    const latest = within(answerOf("Latest answer"));
    await waitFor(() => {
      if (showFooter) {
        expect(latest.getByTestId("AgentMessage/toolbar")).toBeVisible();
        expect(latest.getByTestId("message-time")).toBeVisible();
      } else {
        expect(latest.queryByTestId("AgentMessage/footer")).toBeNull();
      }
    });
    // Completed earlier turns keep their footer.
    expect(
      within(answerOf("Earlier answer")).getByTestId("AgentMessage/toolbar")
    ).toBeInTheDocument();

    currentStatus = { ...IDLE_STATUS };
    await act(async () => {
      await mutate?.(SWR_KEYS.chatSessionStatus("session"));
    });

    await waitFor(() => {
      expect(
        within(answerOf("Latest answer")).getByTestId("AgentMessage/toolbar")
      ).toBeVisible();
    });
    expect(
      within(answerOf("Latest answer")).getByTestId("message-time")
    ).toBeVisible();
  }
);

test.each([
  { label: "root", agentName: null, showFooter: false },
  { label: "background agent", agentName: "researcher", showFooter: true },
])(
  "the latest answer handles a tool request from the $label",
  async ({ agentName, showFooter }) => {
    const approvalPacket: Packet = {
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_APPROVAL_REQUEST,
        approval_id: "req-1",
        tool_call_id: "call-1",
        tool_name: "web_search",
        display_name: "Web Search",
        arguments: {},
        agent_name: agentName,
      },
    };
    const answer = savedAnswer(2, "Waiting on subagent", "Test model", false);
    const tree = new Map<number, Message>([
      [1, { ...question, childrenNodeIds: [2], latestChildNodeId: 2 }],
      [
        2,
        {
          ...answer,
          timeSent: "2026-10-27T00:00:00Z",
          packets: [approvalPacket, ...answer.packets],
        },
      ],
    ]);
    useChatSessionStore
      .getState()
      .updateSessionData("session", { messageTree: tree });

    fetchMock.mockRestore();
    fetchMock = mockFetch({
      [SWR_KEYS.chatSessionStatus("session")]: {
        ...IDLE_STATUS,
        has_active_subagents: agentName !== null,
      },
    });
    render(<ChatUI {...props} />);
    await act(async () => {});

    if (showFooter) {
      expect(screen.getByTestId("AgentMessage/toolbar")).toBeVisible();
      expect(screen.getByTestId("message-time")).toBeVisible();
    } else {
      expect(screen.queryByTestId("AgentMessage/footer")).toBeNull();
    }
  }
);

test.each(["wait_agent", "wait_agents"])(
  "%s shows the waiting step only for agents the root awaits, then restores actions",
  async (toolName) => {
    const placement = { turn_index: 1, tab_index: 0 };
    const answer = savedAnswer(2, "Checking sources", "Test model", false);
    answer.packets.splice(
      -1,
      0,
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: toolName,
          display_name: "Wait for agents",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_ARGS,
          tool_name: toolName,
          tool_args: { targets: ["/root/alpha", "/root/beta"] },
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } }
    );
    useChatSessionStore.getState().updateSessionMessageTree(
      "session",
      new Map([
        [1, question],
        [2, answer],
      ])
    );
    let working = true;
    fetchMock.mockRestore();
    fetchMock = mockFetch({
      [SWR_KEYS.chatSessionStatus("session")]: {
        ...IDLE_STATUS,
        latest_response_id: 2,
        has_active_subagents: true,
      },
      [SWR_KEYS.chatSessionAgents("session")]: () => [
        { id: "1", path: "/root/alpha", status: "complete" },
        {
          id: "2",
          path: "/root/beta",
          status: working ? "running" : "complete",
        },
        { id: "3", path: "/root/independent", status: "running" },
      ],
    });
    let mutate: ScopedMutator | undefined;
    function Harness() {
      mutate = useSWRConfig().mutate;
      return <ChatUI {...props} />;
    }
    render(<Harness />);
    expect(await screen.findByText("Waiting for subagents")).toBeVisible();
    expect(screen.queryByTestId("AgentMessage/footer")).toBeNull();
    working = false;
    await act(async () => {
      await mutate?.([SWR_KEYS.chatSessionAgents("session"), true, false, 2]);
    });
    expect(await screen.findByTestId("AgentMessage/toolbar")).toBeVisible();
    expect(screen.getByText("Waited for subagents")).toBeVisible();

    const followUp = savedAnswer(
      4,
      "Synthesizing results",
      "Test model",
      false
    );
    followUp.parentNodeId = 3;
    followUp.packets = followUp.packets.slice(0, 1);
    act(() => {
      useChatSessionStore.getState().updateSessionData("session", {
        chatState: "streaming",
        messageTree: new Map<number, Message>([
          [1, question],
          [2, { ...answer, childrenNodeIds: [3], latestChildNodeId: 3 }],
          [
            3,
            {
              ...question,
              nodeId: 3,
              messageId: 3,
              parentNodeId: 2,
              type: "agent_results",
              childrenNodeIds: [4],
              latestChildNodeId: 4,
            },
          ],
          [4, followUp],
        ]),
      });
    });
    expect(await screen.findByText("Synthesizing results")).toBeVisible();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByTestId("AgentMessage/toolbar")).toBeNull();
  }
);

test("a folded run with more than five steps shows its active subagent wait", async () => {
  const toolCall = (
    turn_index: number,
    tool_name: string,
    args: Record<string, unknown>
  ): Packet[] => {
    const placement = { turn_index, tab_index: 0 };
    return [
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name,
          display_name: tool_name,
        },
      },
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_ARGS,
          tool_name,
          tool_args: args,
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ];
  };
  const answer = savedAnswer(2, "Checking sources", "Test model", false);
  answer.packets.splice(
    -1,
    0,
    ...[1, 2, 3, 4, 5].flatMap((turn) =>
      toolCall(turn, "lookup", { query: `q${turn}` })
    ),
    ...toolCall(6, "wait_agent", { targets: ["/root/alpha"] })
  );
  useChatSessionStore.getState().updateSessionMessageTree(
    "session",
    new Map([
      [1, question],
      [2, answer],
    ])
  );
  fetchMock.mockRestore();
  fetchMock = mockFetch({
    [SWR_KEYS.chatSessionStatus("session")]: {
      ...IDLE_STATUS,
      latest_response_id: 2,
      has_active_subagents: true,
    },
    [SWR_KEYS.chatSessionAgents("session")]: () => [
      { id: "1", path: "/root/alpha", status: "running" },
    ],
  });
  render(<ChatUI {...props} />);

  const [runHeader] = await screen.findAllByText("Waiting for subagents");
  expect(runHeader).toBeVisible();
  expect(screen.getByText("6 steps")).toBeVisible();
  expect(screen.queryByTestId("AgentMessage/footer")).toBeNull();
});

test("the latest answer hides its footer while chatState is not input", async () => {
  const tree = new Map<number, Message>([
    [1, { ...question, childrenNodeIds: [2], latestChildNodeId: 2 }],
    [
      2,
      {
        ...savedAnswer(2, "Streaming finish", "Test model", false),
        timeSent: "2026-10-27T00:00:00Z",
      },
    ],
  ]);
  useChatSessionStore.getState().updateSessionData("session", {
    chatState: "streaming",
    messageTree: tree,
  });

  render(<ChatUI {...props} />);
  await act(async () => {});

  expect(screen.queryByTestId("AgentMessage/footer")).toBeNull();

  act(() => useChatSessionStore.getState().updateChatState("session", "input"));
  await waitFor(() => {
    expect(screen.getByTestId("AgentMessage/toolbar")).toBeVisible();
  });
});

test("multi-model panels hide their footers while the latest turn is in progress", async () => {
  const tree = new Map<number, Message>([
    [1, { ...question, childrenNodeIds: [2, 3], latestChildNodeId: 3 }],
    [
      2,
      {
        ...savedAnswer(2, "Earlier A", "Model A", true),
        timeSent: "2026-10-27T00:00:00Z",
      },
    ],
    [
      3,
      {
        ...savedAnswer(3, "Earlier B", "Model B", true),
        timeSent: "2026-10-27T00:00:00Z",
        childrenNodeIds: [4],
        latestChildNodeId: 4,
      },
    ],
    [
      4,
      {
        ...question,
        nodeId: 4,
        messageId: 4,
        parentNodeId: 3,
        childrenNodeIds: [5, 6],
        latestChildNodeId: 6,
      },
    ],
    [
      5,
      {
        ...savedAnswer(5, "Latest A", "Model A", true),
        parentNodeId: 4,
        timeSent: "2026-10-27T00:01:00Z",
      },
    ],
    [
      6,
      {
        ...savedAnswer(6, "Latest B", "Model B", true),
        parentNodeId: 4,
        timeSent: "2026-10-27T00:01:00Z",
      },
    ],
  ]);
  useChatSessionStore.getState().updateSessionData("session", {
    chatState: "streaming",
    messageTree: tree,
  });

  render(<ChatUI {...props} />);
  await act(async () => {});

  const answerOf = (text: string) =>
    screen
      .getByText(text)
      .closest<HTMLElement>('[data-testid="onyx-ai-message"]')!;

  for (const text of ["Latest A", "Latest B"]) {
    expect(
      within(answerOf(text)).queryByTestId("AgentMessage/footer")
    ).toBeNull();
  }
  // Earlier multi-model turn keeps its footers.
  for (const text of ["Earlier A", "Earlier B"]) {
    expect(
      within(answerOf(text)).getByTestId("AgentMessage/toolbar")
    ).toBeInTheDocument();
  }

  act(() => useChatSessionStore.getState().updateChatState("session", "input"));
  await waitFor(() => {
    for (const text of ["Latest A", "Latest B"]) {
      expect(
        within(answerOf(text)).getByTestId("AgentMessage/toolbar")
      ).toBeVisible();
      expect(within(answerOf(text)).getByTestId("message-time")).toBeVisible();
    }
  });
});

test("a shared chat shows its own chat without the owner's controls", async () => {
  const tree = new Map<number, Message>([
    [1, { ...question, childrenNodeIds: [2, 3], latestChildNodeId: 3 }],
    [2, savedAnswer(2, "First version", "Test model", false)],
    [3, savedAnswer(3, "Second version", "Test model", false)],
  ]);
  const source: ChatViewSource = {
    messages: getLatestMessageChain(tree),
    messageTree: tree,
    chatState: "input",
    error: null,
    loadError: null,
    hasOlderMessages: false,
  };
  // The mode hides the controls, even where the owner's actions are given
  render(
    <SharedChatContext.Provider value={true}>
      <ChatUI {...props} source={source} onEditMessage={jest.fn()} />
    </SharedChatContext.Provider>
  );
  await act(async () => {});

  // The source's chat, not the store's open chat
  expect(screen.queryByText("Provider declined the request")).toBeNull();
  expect(screen.getByText("Second version")).toBeVisible();
  const answer = screen.getByTestId("onyx-ai-message");
  expect(within(answer).getByTestId("AgentMessage/copy-button")).toBeTruthy();
  // The answer's own model, as a read-only label
  expect(within(answer).getByText("Test model")).toBeVisible();
  for (const control of [
    "AgentMessage/regenerate",
    "AgentMessage/like-button",
    "AgentMessage/dislike-button",
    "MessageSwitcher/container",
  ]) {
    expect(within(answer).queryByTestId(control)).toBeNull();
  }
  expect(screen.queryByTestId("HumanMessage/edit-button")).toBeNull();
});

test("replay waits for speech but accepts a stopped read-aloud with a retained node", async () => {
  const slot = document.createElement("div");
  const scrollToTurn = jest.fn();
  function chat() {
    return (
      <ChatToolsSlot.Provider value={slot}>
        <DevChatTools
          {...props}
          example={false}
          previewDocument={jest.fn()}
          scrollToTurn={scrollToTurn}
        />
      </ChatToolsSlot.Provider>
    );
  }
  mockSpeech.activeMessageNodeId = 2;
  try {
    const view = render(chat());
    // The failed response keeps its toolbar, which loads the voice status.
    await act(async () => {});
    expect(slot).toHaveTextContent(
      "Plays the saved answer without calling a model."
    );
    const replay = () =>
      within(slot).getByRole("button", { name: "Replay last answer" });
    for (const flag of [
      "isTTSPlaying",
      "isManualTTSPlaying",
      "isManualTTSLoading",
      "isTTSLoading",
      "isAwaitingAutoPlaybackStart",
    ] as const) {
      mockSpeech = { activeMessageNodeId: 2, [flag]: true };
      view.rerender(chat());
      expect(replay()).toHaveAttribute("aria-disabled", "true");
      act(() => replay().click());
      expect(scrollToTurn).not.toHaveBeenCalled();
      mockSpeech = { activeMessageNodeId: 2 };
      view.rerender(chat());
      expect(replay()).not.toHaveAttribute("aria-disabled", "true");
    }
    act(() => replay().click());
    expect(scrollToTurn).toHaveBeenCalledTimes(1);
  } finally {
    mockSpeech = {};
  }
});

test("live DevChatTools still hides the latest footer while queued follow-up work is pending", async () => {
  let currentStatus: ChatSessionStatus = {
    ...IDLE_STATUS,
    has_startable_input: true,
  };
  fetchMock.mockRestore();
  fetchMock = mockFetch({
    [SWR_KEYS.llmProviders]: {
      providers: [],
      default_text: null,
      default_vision: null,
      default_search_selection: null,
      default_chat_naming: null,
    },
    [SWR_KEYS.voiceStatus]: { stt_enabled: false, tts_enabled: false },
    [SWR_KEYS.chatSessionStatus("session")]: () => currentStatus,
  });

  useChatSessionStore.getState().updateSessionData("session", {
    messageTree: new Map<number, Message>([
      [1, { ...question, childrenNodeIds: [2], latestChildNodeId: 2 }],
      [
        2,
        {
          ...savedAnswer(2, "Latest answer", "Test model", false),
          timeSent: "2026-10-27T00:01:00Z",
        },
      ],
    ]),
  });

  let mutate: ScopedMutator | undefined;
  function Harness() {
    mutate = useSWRConfig().mutate;
    return (
      <DevChatTools
        {...props}
        example={false}
        previewDocument={jest.fn()}
        scrollToTurn={jest.fn()}
      />
    );
  }
  render(<Harness />);

  await waitFor(() => {
    expect(screen.queryByTestId("AgentMessage/footer")).toBeNull();
  });

  currentStatus = { ...IDLE_STATUS };
  await act(async () => {
    await mutate?.(SWR_KEYS.chatSessionStatus("session"));
  });

  await waitFor(() => {
    expect(screen.getByTestId("AgentMessage/toolbar")).toBeVisible();
  });
});

/** Seeds the chat with one question and Budget's saved answer; with
 * `multiModel`, a second model's answer too. */
function seedBudgetAnswer(agent: Message["agent"], multiModel = false) {
  useChatSessionStore.getState().updateSessionData("session", {
    messageTree: new Map<number, Message>([
      [
        1,
        {
          ...question,
          childrenNodeIds: multiModel ? [2, 3] : [2],
          latestChildNodeId: 2,
        },
      ],
      [
        2,
        { ...savedAnswer(2, "Budget answer", "Test model", multiModel), agent },
      ],
      ...(multiModel
        ? ([
            [
              3,
              { ...savedAnswer(3, "Other answer", "Other model", true), agent },
            ],
          ] as [number, Message][])
        : []),
    ]),
  });
}

const budget = { id: 9, name: "Budget Agent" };

test("an answer by the chat's own agent has no label: the title names the agent", async () => {
  seedBudgetAnswer(budget);
  render(
    <ChatUI
      {...props}
      activeAgent={{ ...props.activeAgent, ...budget }}
      agentInTitle
    />
  );
  await act(async () => {});

  expect(screen.getByText("Budget answer")).toBeVisible();
  expect(screen.queryByTestId("answer-agent")).not.toBeInTheDocument();
});

test("a page with no agent title (a shared chat, the extension) labels its answers", async () => {
  seedBudgetAnswer(budget);
  render(
    <SharedChatContext.Provider value={true}>
      <ChatUI {...props} activeAgent={{ ...props.activeAgent, ...budget }} />
    </SharedChatContext.Provider>
  );
  await act(async () => {});

  expect(screen.getByTestId("answer-agent")).toHaveTextContent("Budget Agent");
});

test.each([false, true])(
  "an answer shows its saved agent when the viewer cannot load it (multi-model: %s)",
  async (multiModel) => {
    seedBudgetAnswer({ ...budget, uploaded_image_id: "gone" }, multiModel);
    render(<ChatUI {...props} />);
    await act(async () => {});

    const label = screen.getByTestId("answer-agent");
    expect(label).toHaveTextContent("Budget Agent");
    // Its image cannot load either, so the label shows the initial.
    expect(label.querySelector("img")).toBeNull();
  }
);
