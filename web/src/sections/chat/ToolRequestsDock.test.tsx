import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  within,
  waitFor,
} from "@tests/setup/test-utils";
import ToolRequestsDock from "@/sections/chat/ToolRequestsDock";
import {
  Packet,
  PacketType,
  StopReason,
  type ToolApprovalResolved,
} from "@/app/app/services/streamingModels";
import type { Message } from "@/app/app/types";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";

function request(tool: string, agentName: string | null = null): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_APPROVAL_REQUEST,
      approval_id: tool,
      tool_call_id: `call-${tool}`,
      tool_name: tool,
      display_name: tool,
      arguments: {},
      agent_name: agentName,
    },
  };
}

function askQuestion(id: string): Packet {
  return {
    placement: { turn_index: 2, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_QUESTION_REQUEST,
      agent_name: null,
      question_request_id: id,
      tool_call_id: `call-${id}`,
      questions: [
        {
          id: "scope",
          header: "Scope",
          question: "Which files?",
          options: [{ label: "Docs", description: "Only the docs." }],
          multi_select: false,
        },
      ],
    },
  };
}

function connectOffer(id: string, browser = false): Packet {
  return {
    placement: { turn_index: 2, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_QUESTION_REQUEST,
      agent_name: null,
      question_request_id: id,
      tool_call_id: `call-${id}`,
      questions: [
        {
          id: browser ? "browser_switch" : "connect",
          header: browser ? "Browser" : "Connect",
          question: browser ? "Check the order." : "Connect Linear?",
          options: [
            { label: browser ? "Switch" : "Connect", description: "" },
            { label: "Not now", description: "" },
          ],
          multi_select: false,
          ...(browser
            ? { browser_switch: "chrome" as const }
            : {
                connect: {
                  integration_id: 4,
                  proactive: false,
                  name: "Linear",
                  needs_admin: false,
                  scopes: [],
                },
              }),
        },
      ],
    },
  };
}

function resolved(
  tool: string,
  outcome: ToolApprovalResolved["outcome"] = "approved"
): Packet {
  return {
    placement: { turn_index: 1, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_APPROVAL_RESOLVED,
      approval_id: tool,
      outcome,
    },
  };
}

const serverStop: Packet = {
  placement: { turn_index: 2, tab_index: 0 },
  obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
};

function question(
  nodeId: number,
  parentNodeId: number | null,
  children: number[]
): Message {
  return {
    nodeId,
    type: "user",
    message: "Question",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId,
    latestChildNodeId: children[0],
    childrenNodeIds: children,
  };
}

function answer(
  nodeId: number,
  parentNodeId: number,
  packets: Packet[],
  extra: Partial<Message> = {}
): Message {
  return {
    nodeId,
    type: "assistant",
    message: "",
    files: [],
    packets,
    toolCall: null,
    parentNodeId,
    latestChildNodeId: nodeId + 1,
    childrenNodeIds: [nodeId + 1],
    ...extra,
  };
}

/** Shows these messages; a child that is not among them is dropped. */
function showChat(messages: Message[], sessionId = "s") {
  const ids = new Set(messages.map((message) => message.nodeId));
  useChatSessionStore.getState().updateSessionMessageTree(
    sessionId,
    new Map(
      messages.map((message) => {
        const children = (message.childrenNodeIds ?? []).filter((id) =>
          ids.has(id)
        );
        return [
          message.nodeId,
          {
            ...message,
            childrenNodeIds: children,
            latestChildNodeId:
              message.latestChildNodeId !== null &&
              message.latestChildNodeId !== undefined &&
              ids.has(message.latestChildNodeId)
                ? message.latestChildNodeId
                : null,
          },
        ];
      })
    )
  );
}

/** The tool of the card that the dock shows. */
function shownTool(): string {
  return (screen.getByText(/ wants to run /).textContent ?? "").replace(
    /^.+ wants to run /,
    ""
  );
}

function renderDock() {
  return render(<ToolRequestsDock modelProviderLookup={new Map()} />);
}

beforeEach(() => {
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: "s" });
  useChatSessionStore.getState().createSession("s");
});

test("shows one waiting request at a time, newest first, with no navigation between them", async () => {
  const user = setupUser();
  showChat([
    question(1, null, [2]),
    // The reply ended: the server resolved its own requests and its agent
    // still waits. A request without an outcome still waits after the stop.
    answer(2, 1, [
      request("agent_tool", "Researcher"),
      request("decided_tool"),
      resolved("decided_tool"),
      request("cancelled_tool"),
      resolved("cancelled_tool", "cancelled"),
      request("unresolved_tool"),
      serverStop,
    ]),
    question(3, 2, [4]),
    answer(4, 3, [request("first_tool"), request("second_tool")]),
  ]);

  renderDock();

  expect(screen.getAllByTestId("tool-approval-card")).toHaveLength(1);
  expect(shownTool()).toBe("second_tool");
  expect(screen.queryByText(/^\d+ of \d+$/)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /request$/ })
  ).not.toBeInTheDocument();
  screen.getByRole("button", { name: "Approve this action once" }).focus();
  await user.keyboard("{ArrowRight}{ArrowLeft}");
  expect(shownTool()).toBe("second_tool");

  const seen = [shownTool()];
  for (const tool of ["second_tool", "first_tool", "unresolved_tool"]) {
    act(() => useToolRequestUi.getState().recordStatus(tool, "approved"));
    seen.push(shownTool());
  }
  expect(seen).toEqual([
    "second_tool",
    "first_tool",
    "unresolved_tool",
    "agent_tool",
  ]);
  // A subagent's request names the subagent in the card's one title line.
  expect(screen.getByText("Researcher wants to run agent_tool")).toBeVisible();
  expect(
    screen.getByTestId("tool-requests-dock").textContent?.match(/wants to/g)
  ).toHaveLength(1);
});

test("a decision moves to the next request, and the dock leaves when none waits", () => {
  showChat([
    question(1, null, [2]),
    answer(2, 1, [
      request("first_tool"),
      request("second_tool"),
      request("third_tool"),
    ]),
  ]);
  renderDock();
  expect(shownTool()).toBe("third_tool");

  act(() => useToolRequestUi.getState().recordStatus("third_tool", "approved"));
  expect(shownTool()).toBe("second_tool");

  act(() =>
    useToolRequestUi.getState().recordStatus("second_tool", "rejected")
  );
  expect(shownTool()).toBe("first_tool");

  act(() => useToolRequestUi.getState().recordStatus("first_tool", "approved"));
  expect(screen.queryByTestId("tool-requests-dock")).not.toBeInTheDocument();
});

test("a newer request never replaces the card on screen", () => {
  const packets = [request("first_tool")];
  showChat([question(1, null, [2]), answer(2, 1, packets)]);
  renderDock();
  expect(shownTool()).toBe("first_tool");

  const withSecond = [...packets, request("second_tool")];
  act(() => showChat([question(1, null, [2]), answer(2, 1, withSecond)]));
  expect(shownTool()).toBe("first_tool");
  // The newer request shows once the user decides the one on screen.
  act(() => useToolRequestUi.getState().recordStatus("first_tool", "approved"));
  expect(shownTool()).toBe("second_tool");

  // Once the dock empties, the next pick is the newest again.
  act(() =>
    useToolRequestUi.getState().recordStatus("second_tool", "approved")
  );
  expect(screen.queryByTestId("tool-requests-dock")).not.toBeInTheDocument();
  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [
        ...withSecond,
        request("third_tool"),
        request("fourth_tool"),
      ]),
    ])
  );
  expect(shownTool()).toBe("fourth_tool");
});

test("a new request is announced politely", () => {
  const packets = [request("first_tool")];
  showChat([question(1, null, [2]), answer(2, 1, packets)]);
  renderDock();
  const dock = screen.getByTestId("tool-requests-dock");
  const live = dock.querySelector('[aria-live="polite"]');
  expect(live).toHaveTextContent("");

  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [...packets, request("second_tool")]),
    ])
  );
  expect(live).toHaveTextContent("New request: second_tool");
  expect(dock.querySelectorAll("[aria-live]")).toHaveLength(1);
});

test("after a decision the focus moves to the next card's title, or to the input", async () => {
  const user = setupUser();
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockReturnValue(new Promise<Response>(() => {}));
  const onEmptied = jest.fn();
  showChat([
    question(1, null, [2]),
    answer(2, 1, [request("first_tool"), request("second_tool")]),
  ]);
  render(
    <ToolRequestsDock modelProviderLookup={new Map()} onEmptied={onEmptied} />
  );
  screen.getByRole("button", { name: "Approve this action once" }).focus();

  act(() =>
    useToolRequestUi.getState().recordStatus("second_tool", "approved")
  );
  expect(shownTool()).toBe("first_tool");
  const focused = document.activeElement;
  // The card's announcement is its title (`data-request-title`).
  expect(focused).toHaveAttribute("data-request-title");
  expect(focused).toHaveTextContent("first_tool");
  // Enter on the card decides nothing.
  await user.keyboard("{Enter}");
  expect(fetchSpy).not.toHaveBeenCalled();
  expect(shownTool()).toBe("first_tool");

  act(() => useToolRequestUi.getState().recordStatus("first_tool", "approved"));
  expect(onEmptied).toHaveBeenCalledTimes(1);
  fetchSpy.mockRestore();
});

test("after a decision the focus moves to the title of a next question", () => {
  showChat([
    question(1, null, [2]),
    answer(2, 1, [askQuestion("q")]),
    question(3, 2, [4]),
    answer(4, 3, [request("first_tool")]),
  ]);
  renderDock();
  screen.getByRole("button", { name: "Approve this action once" }).focus();

  act(() => useToolRequestUi.getState().recordStatus("first_tool", "approved"));
  expect(screen.getByTestId("tool-question-card")).toBeVisible();
  expect(document.activeElement).toHaveAttribute("data-request-title");
  expect(document.activeElement).toHaveTextContent(/^Which files\?$/);
});

test("a click whose press started on the previous card does not reach the next one", () => {
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockReturnValue(new Promise<Response>(() => {}));
  showChat([
    question(1, null, [2]),
    answer(2, 1, [request("first_tool"), request("second_tool")]),
  ]);
  renderDock();
  const approve = () =>
    screen.getByRole("button", { name: "Approve this action once" });
  fireEvent.pointerDown(approve());
  act(() =>
    useToolRequestUi.getState().recordStatus("second_tool", "approved")
  );
  expect(shownTool()).toBe("first_tool");

  fireEvent.click(approve(), { detail: 1 });
  expect(fetchSpy).not.toHaveBeenCalled();

  fireEvent.pointerDown(approve());
  fireEvent.click(approve(), { detail: 1 });
  expect(fetchSpy).toHaveBeenCalledTimes(1);
  fetchSpy.mockRestore();
});

test("shows a waiting question with its answers", () => {
  showChat([
    question(1, null, [2]),
    answer(2, 1, [request("create_issue"), askQuestion("q")]),
  ]);

  renderDock();

  expect(screen.getByTestId("tool-question-card")).toBeVisible();
  // The card's screen-reader announcement repeats its title.
  expect(
    screen.getByText("Which files?", {
      ignore: '[role="status"] *, script, style',
    })
  ).toBeVisible();
  expect(screen.queryByTestId("tool-approval-card")).not.toBeInTheDocument();
});

test("an offer to connect an app waits in the dock until its saved answer arrives", async () => {
  jest
    .spyOn(global, "fetch")
    .mockImplementation(
      async () => new Response(JSON.stringify([]), { status: 200 })
    );
  const offered = [connectOffer("c"), serverStop];
  showChat([question(1, null, [2]), answer(2, 1, offered)]);
  renderDock();
  expect(await screen.findByTestId("tool-connect-card")).toBeVisible();
  expect(
    screen.getByText("Onyx suggests connecting Linear", {
      ignore: '[role="status"] *, script, style',
    })
  ).toBeVisible();

  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [
        ...offered,
        {
          placement: { turn_index: 2, tab_index: 0 },
          obj: {
            type: PacketType.TOOL_QUESTION_RESOLVED,
            question_request_id: "c",
            outcome: "answered",
            answered_via: "card",
            answers: [{ question_id: "connect", option_labels: ["Not now"] }],
          },
        },
      ]),
    ])
  );
  expect(screen.queryByTestId("tool-requests-dock")).not.toBeInTheDocument();
  jest.restoreAllMocks();
});

test.each(["connect", "browser-switch"])(
  "approvals take priority over a %s offer",
  async (kind) => {
    jest
      .spyOn(global, "fetch")
      .mockImplementation(async () => new Response("[]"));
    const messages = [
      question(1, null, [2]),
      answer(2, 1, [
        request("create_issue"),
        connectOffer("c", kind === "browser-switch"),
      ]),
    ];
    showChat(messages);
    renderDock();
    expect(shownTool()).toBe("create_issue");
    expect(
      screen.queryByRole("button", { name: /Next/ })
    ).not.toBeInTheDocument();
    act(() =>
      useToolRequestUi.getState().recordStatus("create_issue", "approved")
    );
    const card = await screen.findByTestId(`tool-${kind}-card`);
    expect(card).toBeVisible();
    act(() => showChat([...messages, question(3, 2, [4]), answer(4, 3, [])]));
    // Only app offers survive the next turn.
    await waitFor(() => expect(card.isConnected).toBe(kind === "connect"));
    jest.restoreAllMocks();
  }
);

test("a connect card that arrives keeps the request that pauses the turn on screen", async () => {
  jest
    .spyOn(global, "fetch")
    .mockImplementation(
      async () => new Response(JSON.stringify([]), { status: 200 })
    );
  showChat([question(1, null, [2]), answer(2, 1, [request("send_message")])]);
  renderDock();
  expect(shownTool()).toBe("send_message");

  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [request("send_message"), connectOffer("c")]),
    ])
  );
  expect(screen.getByTestId("tool-approval-card")).toBeVisible();
  expect(shownTool()).toBe("send_message");
  jest.restoreAllMocks();
});

test("a request that pauses the turn replaces a connect card on screen", async () => {
  jest
    .spyOn(global, "fetch")
    .mockImplementation(
      async () => new Response(JSON.stringify([]), { status: 200 })
    );
  showChat([question(1, null, [2]), answer(2, 1, [connectOffer("c")])]);
  renderDock();
  expect(await screen.findByTestId("tool-connect-card")).toBeVisible();

  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [connectOffer("c"), request("send_message")]),
    ])
  );
  expect(screen.getByTestId("tool-approval-card")).toBeVisible();
  expect(shownTool()).toBe("send_message");
  jest.restoreAllMocks();
});

test("a card that a new offer of its app supersedes leaves the dock", async () => {
  jest
    .spyOn(global, "fetch")
    .mockImplementation(
      async () => new Response(JSON.stringify([]), { status: 200 })
    );
  showChat([
    question(1, null, [2]),
    answer(2, 1, [
      connectOffer("older"),
      {
        placement: { turn_index: 2, tab_index: 0 },
        obj: {
          type: PacketType.TOOL_QUESTION_RESOLVED,
          question_request_id: "older",
          outcome: "cancelled",
        },
      },
      connectOffer("newer"),
    ]),
  ]);
  renderDock();

  expect(await screen.findByTestId("tool-connect-card")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /Next/ })
  ).not.toBeInTheDocument();
  jest.restoreAllMocks();
});

test("names the model of each answer in a multi-model turn", () => {
  showChat([
    question(1, null, [2, 3]),
    answer(2, 1, [request("left_tool")], {
      modelDisplayName: "Model A",
      isMultiModelResponse: true,
    }),
    answer(3, 1, [request("right_tool")], {
      modelDisplayName: "Model B",
      isMultiModelResponse: true,
    }),
  ]);

  renderDock();

  // The card's one title line names the model that asks.
  const dock = screen.getByTestId("tool-requests-dock");
  expect(
    within(dock).getByText("Model B wants to run right_tool")
  ).toBeVisible();
  act(() => useToolRequestUi.getState().recordStatus("right_tool", "approved"));
  expect(
    within(dock).getByText("Model A wants to run left_tool")
  ).toBeVisible();
  expect(dock.textContent?.match(/wants to/g)).toHaveLength(1);
});

test("a nudge shows the request that it points at", () => {
  Element.prototype.scrollIntoView = jest.fn();
  showChat([
    question(1, null, [2]),
    answer(2, 1, [request("first_tool"), request("second_tool")]),
  ]);
  renderDock();
  expect(shownTool()).toBe("second_tool");

  act(() => useToolRequestUi.getState().nudgeRequest("first_tool"));

  expect(shownTool()).toBe("first_tool");
});

test("switching chats opens the other chat on its newest request and announces nothing", () => {
  Element.prototype.scrollIntoView = jest.fn();
  useChatSessionStore.getState().createSession("t");
  showChat([
    question(1, null, [2]),
    answer(2, 1, [request("first_tool"), request("second_tool")]),
  ]);
  showChat(
    [
      question(1, null, [2]),
      answer(2, 1, [request("other_old"), request("other_new")]),
    ],
    "t"
  );
  renderDock();
  act(() => useToolRequestUi.getState().nudgeRequest("first_tool"));
  expect(shownTool()).toBe("first_tool");

  act(() => useChatSessionStore.setState({ currentSessionId: "t" }));

  expect(shownTool()).toBe("other_new");
  expect(
    screen
      .getByTestId("tool-requests-dock")
      .querySelector('[aria-live="polite"]')
  ).toHaveTextContent("");
});

test("the same announcement twice is a new node each time", () => {
  const named = (id: string): Packet => {
    const packet = request(id);
    return { ...packet, obj: { ...packet.obj, display_name: "Dup" } } as Packet;
  };
  showChat([question(1, null, [2]), answer(2, 1, [request("first_tool")])]);
  renderDock();
  const live = () =>
    screen
      .getByTestId("tool-requests-dock")
      .querySelector('[aria-live="polite"]');
  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [request("first_tool"), named("dup_a")]),
    ])
  );
  const first = live()?.firstElementChild;
  expect(first).toHaveTextContent("New request: Dup");
  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [request("first_tool"), named("dup_a"), named("dup_b")]),
    ])
  );
  expect(live()?.firstElementChild).toHaveTextContent("New request: Dup");
  expect(live()?.firstElementChild).not.toBe(first);
});

test.each([
  ["with the end of the load", true],
  ["before the load ends", false],
])(
  "the requests that an uncached chat's load brings %s are not announced",
  (_, together) => {
    useChatSessionStore
      .getState()
      .updateSessionData("s", { historyLoad: new AbortController() });
    renderDock();
    const live = () =>
      screen
        .getByTestId("tool-requests-dock")
        .querySelector('[aria-live="polite"]');
    const loaded = [
      question(1, null, [2]),
      answer(2, 1, [request("first_tool"), request("second_tool")]),
    ];
    act(() => {
      showChat(loaded);
      if (together)
        useChatSessionStore
          .getState()
          .updateSessionData("s", { historyLoad: null });
    });
    if (!together)
      act(() =>
        useChatSessionStore
          .getState()
          .updateSessionData("s", { historyLoad: null })
      );
    expect(live()).toHaveTextContent("");

    // A request that arrives after the load is new.
    act(() =>
      showChat([
        question(1, null, [2]),
        answer(2, 1, [
          request("first_tool"),
          request("second_tool"),
          request("third_tool"),
        ]),
      ])
    );
    expect(live()).toHaveTextContent("New request: third_tool");
  }
);

test("previews a seeded approval without posting a decision", async () => {
  showChat([question(1, null, [2]), answer(2, 1, [request("dev-review")])]);
  renderDock();
  const card = screen.getByTestId("tool-approval-card");
  expect(card).toBeVisible();
  expect(card.closest("[data-dock-card]")).toHaveAttribute("inert");
  const fetchSpy = jest.spyOn(global, "fetch");
  try {
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Approve this action once" })
      );
    });
    expect(fetchSpy).not.toHaveBeenCalled();
  } finally {
    fetchSpy.mockRestore();
  }
});

test("previews seeded questions without posting and yields to real requests", async () => {
  showChat([question(1, null, [2]), answer(2, 1, [askQuestion("dev-study")])]);
  renderDock();
  const card = screen.getByTestId("tool-question-card");
  expect(card).toBeVisible();
  expect(card.closest("[data-dock-card]")).toHaveAttribute("inert");
  const fetchSpy = jest.spyOn(global, "fetch");
  try {
    fireEvent.click(screen.getByRole("radio", { name: /^Docs/ }));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Submit" }));
    });
    expect(fetchSpy).not.toHaveBeenCalled();
  } finally {
    fetchSpy.mockRestore();
  }
  act(() =>
    showChat([
      question(1, null, [2]),
      answer(2, 1, [request("live"), askQuestion("dev-study")]),
    ])
  );
  expect(shownTool()).toBe("live");
  expect(
    screen.getByTestId("tool-approval-card").closest("[data-dock-card]")
  ).not.toHaveAttribute("inert");
});
