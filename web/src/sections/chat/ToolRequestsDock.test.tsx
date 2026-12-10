import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  within,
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
  return (
    screen.getByRole("button", { name: /^Approval requested: / }).textContent ??
    ""
  ).replace(/^.+ wants to run /, "");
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

test("shows one waiting request at a time, newest first, with arrows between them", async () => {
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
  expect(screen.getByText("1 of 4")).toBeVisible();
  expect(shownTool()).toBe("second_tool");
  const previous = screen.getByRole("button", { name: "Previous request" });
  const next = screen.getByRole("button", { name: "Next request" });
  expect(previous).toBeDisabled();

  for (const tool of ["first_tool", "unresolved_tool", "agent_tool"]) {
    await user.click(next);
    expect(shownTool()).toBe(tool);
  }
  expect(screen.getByText("4 of 4")).toBeVisible();
  expect(next).toBeDisabled();
  expect(screen.getByText("Researcher wants to run agent_tool")).toBeVisible();
  // A subagent's request names the subagent in the card's one title line.
  expect(
    screen.getByTestId("tool-requests-dock").textContent?.match(/wants to/g)
  ).toHaveLength(1);
  await user.click(previous);
  expect(screen.getByText("Onyx wants to run unresolved_tool")).toBeVisible();
  await user.click(next);

  await user.click(previous);
  expect(shownTool()).toBe("unresolved_tool");
});

test("a decision moves to the next request, and the dock leaves when none waits", async () => {
  const user = setupUser();
  showChat([
    question(1, null, [2]),
    answer(2, 1, [
      request("first_tool"),
      request("second_tool"),
      request("third_tool"),
    ]),
  ]);
  renderDock();
  await user.click(screen.getByRole("button", { name: "Next request" }));
  expect(shownTool()).toBe("second_tool");

  act(() =>
    useToolRequestUi.getState().recordStatus("second_tool", "approved")
  );
  expect(shownTool()).toBe("first_tool");
  expect(screen.getByText("2 of 2")).toBeVisible();

  act(() => useToolRequestUi.getState().recordStatus("first_tool", "rejected"));
  expect(shownTool()).toBe("third_tool");
  expect(screen.queryByText(/ of /)).not.toBeInTheDocument();

  act(() => useToolRequestUi.getState().recordStatus("third_tool", "approved"));
  expect(screen.queryByTestId("tool-requests-dock")).not.toBeInTheDocument();
});

test("a newer request never replaces the card on screen; only the count changes", async () => {
  const packets = [request("first_tool")];
  showChat([question(1, null, [2]), answer(2, 1, packets)]);
  renderDock();
  expect(shownTool()).toBe("first_tool");

  const withSecond = [...packets, request("second_tool")];
  act(() => showChat([question(1, null, [2]), answer(2, 1, withSecond)]));
  expect(shownTool()).toBe("first_tool");
  expect(screen.getByText("2 of 2")).toBeVisible();

  // Once the dock empties, the next pick is the newest again.
  act(() => {
    useToolRequestUi.getState().recordStatus("first_tool", "approved");
    useToolRequestUi.getState().recordStatus("second_tool", "approved");
  });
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
  expect(screen.getByText("1 of 2")).toBeVisible();
});

test("a new request is announced politely, and the position is not", () => {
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
  expect(screen.getByText("2 of 2")).not.toHaveAttribute("aria-live");
  expect(dock.querySelectorAll("[aria-live]")).toHaveLength(1);
});

test("left and right arrow keys move between requests", async () => {
  const user = setupUser();
  showChat([
    question(1, null, [2]),
    answer(2, 1, [request("first_tool"), request("second_tool")]),
  ]);
  renderDock();
  const approve = () =>
    screen.getByRole("button", { name: "Approve this action once" });
  approve().focus();

  await user.keyboard("{ArrowRight}");
  expect(shownTool()).toBe("first_tool");
  // The focus stays on the card that shows.
  expect(approve()).toHaveFocus();
  await user.keyboard("{ArrowLeft}");
  expect(shownTool()).toBe("second_tool");
  expect(approve()).toHaveFocus();
});

test("after a decision the focus moves to the next card's first action, or to the input", async () => {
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
  expect(
    screen.getByRole("button", { name: "Approve this action once" })
  ).toHaveFocus();

  act(() => useToolRequestUi.getState().recordStatus("first_tool", "approved"));
  expect(onEmptied).toHaveBeenCalledTimes(1);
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
  expect(screen.getByText("Which files?")).toBeVisible();
  expect(screen.getByText("1 of 2")).toBeVisible();
});

test("names the model of each answer in a multi-model turn", async () => {
  const user = setupUser();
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
  await user.click(screen.getByRole("button", { name: "Next request" }));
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

test("switching chats opens the other chat on its newest request and announces nothing", async () => {
  const user = setupUser();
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
  await user.click(screen.getByRole("button", { name: "Next request" }));
  expect(shownTool()).toBe("first_tool");

  act(() => useChatSessionStore.setState({ currentSessionId: "t" }));

  expect(shownTool()).toBe("other_new");
  expect(screen.getByText("1 of 2")).toBeVisible();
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
    useChatSessionStore.getState().setIsFetchingChatMessages("s", true);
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
        useChatSessionStore.getState().setIsFetchingChatMessages("s", false);
    });
    if (!together)
      act(() =>
        useChatSessionStore.getState().setIsFetchingChatMessages("s", false)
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
