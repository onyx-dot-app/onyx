import { act, renderHook, waitFor } from "@testing-library/react";
import { KeptPage } from "@opal/navigation";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import { SWRConfig, useSWRConfig } from "swr";
import { SUBMIT_MESSAGE_TYPES } from "@/lib/extension/constants";
import {
  Packet,
  PacketType,
  StopReason,
} from "@/app/app/services/streamingModels";
import {
  useAnswerWithMessage,
  useChatSessionQueue,
  useChatSessionStatus,
  useChatSubagents,
  useCompactionCheckOnReturn,
  useJumpToLatestReason,
  useNewChatRightPanelReset,
  useOpenArtifactFromUrl,
  usePublishedFiles,
  useAwaitingUser,
  useComposerHistory,
  type ComposerHistoryEntry,
  useSendChatMessageFromURL,
  useSpawnedSubagents,
  useWaitingQuestionIds,
} from "@/lib/chat/hooks";
import type { BackendChatSession, Message } from "@/app/app/types";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { endedRunStatus } from "@/lib/chat/runStatus";
import { refreshChatSession } from "@/lib/chat/settleChatSession";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { postQuestionAnswers } from "@/lib/chat/svc";
import { FetchError } from "@/lib/fetcher";
import { openCardFileAction } from "@/lib/chat/rightPanel";
import { useAppPosition } from "@/lib/navigation/hooks";
import { loadCompactionMarks } from "@/lib/chat/pagedSession";
import { COMPACTION_CHECK_DELAY_MS } from "@/lib/chat/contextCompaction";
import { upsertMessages } from "@/app/app/services/messageTree";
import { startChatLoad } from "@/lib/chat/publishedFiles";

jest.mock("next-intl", () => ({ useTranslations: () => (key: string) => key }));
jest.mock("@/lib/chat/svc", () => ({
  ...jest.requireActual("@/lib/chat/svc"),
  postQuestionAnswers: jest.fn(),
}));
jest.mock("@/lib/chat/pagedSession", () => ({
  ...jest.requireActual("@/lib/chat/pagedSession"),
  loadCompactionMarks: jest.fn(async () => true),
}));
jest.mock("@/lib/chat/settleChatSession", () => ({
  ...jest.requireActual("@/lib/chat/settleChatSession"),
  refreshChatSession: jest.fn(async () => {}),
}));
const SEND_ON_LOAD_PARAMS = new URLSearchParams({
  "user-prompt": "hello",
  "send-on-load": "true",
  tags: "eng",
});
let mockSearchParams = SEND_ON_LOAD_PARAMS;
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  useNavigation: () => ({ go: jest.fn() }),
  useSearchParams: () => mockSearchParams,
}));
jest.mock("@/lib/projects/providers", () => ({
  useProjectsContext: () => ({ currentMessageFiles: [] }),
}));
jest.mock("@/lib/connectors/hooks", () => ({
  useAvailableSources: () => ({
    availableSources: [],
    isLoading: false,
    settled: true,
    error: undefined,
  }),
}));

function request(
  approvalId: string,
  turnIndex: number,
  agentName: string | null = null
): Packet {
  return {
    placement: { turn_index: turnIndex, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_APPROVAL_REQUEST,
      approval_id: approvalId,
      tool_call_id: `call-${approvalId}`,
      tool_name: "mcp__github__create_issue",
      display_name: "Create issue",
      arguments: { title: "Bug" },
      agent_name: agentName,
    },
  };
}

function resolved(approvalId: string, turnIndex: number): Packet {
  return {
    placement: { turn_index: turnIndex, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_APPROVAL_RESOLVED,
      approval_id: approvalId,
      outcome: "approved",
    },
  };
}

function question(
  questionRequestId: string,
  turnIndex: number,
  agentName: string | null = null
): Packet {
  return {
    placement: { turn_index: turnIndex, tab_index: 0 },
    obj: {
      type: PacketType.TOOL_QUESTION_REQUEST,
      agent_name: agentName,
      question_request_id: questionRequestId,
      tool_call_id: `call-${questionRequestId}`,
      questions: [
        {
          id: "scope",
          header: "Scope",
          question: "Which scope?",
          options: [
            { label: "All", description: "Every file." },
            { label: "Some", description: "Some files." },
          ],
          multi_select: false,
        },
      ],
    },
  };
}

beforeEach(() =>
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  })
);

describe("useAwaitingUser", () => {
  it("waits for the reply's open request until its resolution arrives", () => {
    const packets = [
      request("first", 1),
      request("second", 2),
      resolved("first", 1),
    ];

    const { result } = renderHook(() => useAwaitingUser(packets));

    expect(result.current).toBe("approval");
  });

  it("follows packets appended to the same array", () => {
    const packets: Packet[] = [request("first", 1)];
    const { result, rerender } = renderHook(() => useAwaitingUser(packets));
    expect(result.current).toBe("approval");

    packets.push(resolved("first", 1));
    rerender();

    expect(result.current).toBeNull();
  });

  it("stops waiting once this client decided the request", () => {
    const packets = [request("first", 1)];
    const { result } = renderHook(() => useAwaitingUser(packets));

    act(() => useToolRequestUi.getState().recordStatus("first", "approved"));

    expect(result.current).toBeNull();
  });

  it.each([
    ["request", request("agent", 1, "Researcher")],
    ["question", question("agent", 1, "Researcher")],
  ])("does not wait on a background agent's %s", (_, packet) => {
    const packets = [packet];

    const { result } = renderHook(() => useAwaitingUser(packets));

    expect(result.current).toBeNull();
  });

  it("waits for answers until the question is resolved", () => {
    const packets: Packet[] = [question("q", 1)];
    const { result, rerender } = renderHook(() => useAwaitingUser(packets));
    expect(result.current).toBe("answer");

    packets.push({
      placement: { turn_index: 1, tab_index: 0 },
      obj: {
        type: PacketType.TOOL_QUESTION_RESOLVED,
        question_request_id: "q",
        outcome: "answered",
        answered_via: "message",
        answers: null,
        message: "Only the docs folder",
      },
    });
    rerender();

    expect(result.current).toBeNull();
  });
});

describe("useAwaitingUser in a chat that the viewer only reads", () => {
  function readOnly({ children }: { children: React.ReactNode }) {
    return (
      <SharedChatContext.Provider value={true}>
        {children}
      </SharedChatContext.Provider>
    );
  }

  it("waits for the owner's approval, not the viewer's", () => {
    const packets = [request("a", 1)];

    const { result } = renderHook(() => useAwaitingUser(packets), {
      wrapper: readOnly,
    });

    expect(result.current).toBe("ownerApproval");
  });

  it("waits for the owner's answer, not the viewer's", () => {
    const packets = [question("q", 1)];

    const { result } = renderHook(() => useAwaitingUser(packets), {
      wrapper: readOnly,
    });

    expect(result.current).toBe("ownerAnswer");
  });
});

describe("useAnswerWithMessage", () => {
  beforeEach(() => {
    jest.mocked(postQuestionAnswers).mockReset();
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: "answer-session",
    });
  });

  it("shows as answered only the questions that the server answered", async () => {
    jest.mocked(postQuestionAnswers).mockResolvedValue({
      question_request_id: "root",
      answered_question_request_ids: ["root", "foreground"],
      continuation: null,
    });
    const { result } = renderHook(() => useAnswerWithMessage());

    await act(async () => {
      expect(
        await result.current(["root", "foreground", "background"], "Only Ana")
      ).toBe(true);
    });

    expect(postQuestionAnswers).toHaveBeenCalledWith("root", {
      message: "Only Ana",
    });
    expect(
      Object.fromEntries(useToolRequestUi.getState().localAnswers)
    ).toEqual({
      root: { kind: "answered", answers: null, message: "Only Ana" },
      foreground: { kind: "answered", answers: null, message: "Only Ana" },
    });
  });

  it("closes only the question that the server refused", async () => {
    jest
      .mocked(postQuestionAnswers)
      .mockRejectedValue(new FetchError("Conflict", 409, null));
    const statusRead = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(
        new Response(
          JSON.stringify({ is_processing: false, current_stream: null })
        )
      );
    const { result } = renderHook(() => useAnswerWithMessage());

    await act(async () => {
      expect(await result.current(["root", "background"], "Only Ana")).toBe(
        false
      );
    });

    expect(
      Object.fromEntries(useToolRequestUi.getState().localAnswers)
    ).toEqual({ root: { kind: "closed" } });
    await waitFor(() => expect(statusRead).toHaveBeenCalled());
    statusRead.mockRestore();
  });
});

describe("useChatSessionQueue", () => {
  beforeEach(() => jest.mocked(refreshChatSession).mockClear());
  afterEach(() => jest.restoreAllMocks());

  function serveStatus(
    approvalsVersion: string,
    latestResponseId: number | null = null
  ) {
    return jest.spyOn(global, "fetch").mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            is_processing: false,
            current_stream: null,
            has_startable_input: false,
            has_active_subagents: false,
            latest_response_id: latestResponseId,
            approvals_version: approvalsVersion,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
    );
  }

  function startChat(sessionId: string) {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: sessionId,
    });
    useChatSessionStore
      .getState()
      .createSession(sessionId, { chatState: "input" });
  }

  it("does not refresh a started chat that has no approval request", async () => {
    startChat("clean-session");
    const fetchMock = serveStatus("");

    renderHook(() => useChatSessionQueue(true));

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(refreshChatSession).not.toHaveBeenCalled();
  });

  it("refreshes a started chat whose first status read already holds a request", async () => {
    startChat("asked-session");
    serveStatus("1/0/2026-11-15 05:00:00/None");

    renderHook(() => useChatSessionQueue(true));

    await waitFor(() =>
      expect(refreshChatSession).toHaveBeenCalledWith(
        "asked-session",
        expect.any(String)
      )
    );
  });

  it("refreshes when the selected response is cached on another branch", async () => {
    startChat("branched");
    const answer: Message = {
      type: "assistant",
      nodeId: 2,
      messageId: 2,
      parentNodeId: 1,
      latestChildNodeId: null,
      message: "",
      files: [],
      packets: [],
      toolCall: null,
    };
    useChatSessionStore.getState().updateSessionMessageTree(
      "branched",
      new Map<number, Message>([
        [
          1,
          {
            ...answer,
            type: "user",
            nodeId: 1,
            messageId: 1,
            parentNodeId: null,
            childrenNodeIds: [2, 3],
            latestChildNodeId: 2,
          },
        ],
        [2, answer],
        [3, { ...answer, nodeId: 3, messageId: 3 }],
      ])
    );
    serveStatus("", 3);
    renderHook(() => useChatSessionQueue(true));
    await waitFor(() =>
      expect(refreshChatSession).toHaveBeenCalledWith(
        "branched",
        expect.any(String)
      )
    );
  });

  it("polls the status while a shown request waits, so a decision made elsewhere arrives", async () => {
    startChat("waiting-session");
    const node = (
      nodeId: number,
      type: Message["type"],
      parentNodeId: number | null
    ): Message => ({
      nodeId,
      messageId: nodeId,
      type,
      message: "",
      files: [],
      packets: type === "assistant" ? [request("a", 1)] : [],
      toolCall: null,
      parentNodeId,
      latestChildNodeId: type === "user" ? 2 : null,
    });
    useChatSessionStore.getState().updateSessionMessageTree(
      "waiting-session",
      new Map([
        [1, node(1, "user", null)],
        [2, node(2, "assistant", 1)],
      ])
    );
    const fetchMock = serveStatus("");
    const statusReads = () =>
      fetchMock.mock.calls.filter(([input]) =>
        String(input).endsWith("/status")
      ).length;

    renderHook(() => useChatSessionQueue(true));

    await waitFor(() => expect(statusReads()).toBeGreaterThanOrEqual(2), {
      timeout: 5000,
    });
  });

  it("refreshes an incognito chat whose approvals changed, without its server queue", async () => {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: "incognito-session",
    });
    useChatSessionStore.getState().createSession("incognito-session", {
      incognito: true,
      chatState: "input",
      approvalsVersion: "1",
    });
    const fetchMock = jest.spyOn(global, "fetch").mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            is_processing: false,
            current_stream: null,
            has_startable_input: false,
            has_active_subagents: true,
            latest_response_id: null,
            approvals_version: "2",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
    );

    renderHook(() => useChatSessionQueue(false));

    await waitFor(() =>
      expect(refreshChatSession).toHaveBeenCalledWith(
        "incognito-session",
        expect.any(String)
      )
    );
    // Only the status is read; an incognito chat has no pending list.
    expect(
      fetchMock.mock.calls.every(([input]) => String(input).endsWith("/status"))
    ).toBe(true);
  });
});

describe("useChatSessionStatus", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => {
    jest.useRealTimers();
    jest.restoreAllMocks();
  });

  async function passPoll(): Promise<void> {
    await act(async () => {
      await jest.advanceTimersByTimeAsync(2500);
    });
  }

  function serveIdleStatus(response?: {
    id: number;
    status: Message["responseStatus"];
  }) {
    return jest.spyOn(global, "fetch").mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            is_processing: false,
            current_stream: null,
            has_startable_input: false,
            has_active_subagents: false,
            latest_response_id: response?.id ?? null,
            latest_response_status: response?.status ?? null,
            approvals_version: "",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
    );
  }

  function statusReads(fetchMock: jest.SpyInstance): number {
    return fetchMock.mock.calls.filter(([input]) =>
      String(input).endsWith("/status")
    ).length;
  }

  function startChat(
    sessionId: string,
    chatState: "input" | "streaming",
    packets: Packet[],
    responseStatus?: Message["responseStatus"]
  ) {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: sessionId,
    });
    useChatSessionStore.getState().createSession(sessionId, { chatState });
    const user: Message = {
      nodeId: 1,
      messageId: 1,
      type: "user",
      message: "",
      files: [],
      packets: [],
      toolCall: null,
      parentNodeId: null,
      latestChildNodeId: 2,
    };
    useChatSessionStore.getState().updateSessionMessageTree(
      sessionId,
      new Map([
        [1, user],
        [
          2,
          {
            ...user,
            nodeId: 2,
            messageId: 2,
            type: "assistant",
            packets,
            responseStatus,
            parentNodeId: 1,
            latestChildNodeId: null,
          },
        ],
      ])
    );
  }

  // Each hook gets its own SWR cache, so each reads the status itself.
  function fresh({ children }: { children: React.ReactNode }) {
    return (
      <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
        {children}
      </SWRConfig>
    );
  }

  it("reads an idle chat's status once", async () => {
    startChat("idle-session", "input", []);
    const fetchMock = serveIdleStatus();

    renderHook(() => useChatSessionStatus("idle-session"), { wrapper: fresh });

    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    await passPoll();
    expect(statusReads(fetchMock)).toBe(1);
  });

  it("loads a continuation that finishes between polls with the same ID and approvals version", async () => {
    jest.mocked(refreshChatSession).mockClear();
    startChat("finished", "input", [request("a", 1)], "suspended");
    const response = {
      id: 2,
      status: "suspended" as Message["responseStatus"],
    };
    const fetchMock = serveIdleStatus(response);
    renderHook(() => useChatSessionQueue(true), { wrapper: fresh });
    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    await passPoll();
    expect(refreshChatSession).not.toHaveBeenCalled();

    // History sees the decision before dispatch starts the continuation.
    act(() => {
      const store = useChatSessionStore.getState();
      const tree = new Map(store.sessions.get("finished")?.messageTree);
      const reply = tree.get(2)!;
      tree.set(2, { ...reply, packets: [...reply.packets, resolved("a", 1)] });
      store.updateSessionMessageTree("finished", tree);
    });
    await passPoll();
    expect(refreshChatSession).not.toHaveBeenCalled();

    response.status = "complete";
    await passPoll();
    expect(refreshChatSession).toHaveBeenCalledTimes(1);
    expect(refreshChatSession).toHaveBeenCalledWith(
      "finished",
      expect.any(String)
    );
    await passPoll();
    expect(refreshChatSession).toHaveBeenCalledTimes(1);
  });

  it("keeps polling when a suspended reply already includes the decision", async () => {
    startChat(
      "resuming",
      "input",
      [request("a", 1), resolved("a", 1)],
      "suspended"
    );
    const fetchMock = serveIdleStatus();
    renderHook(() => useChatSessionStatus("resuming"), { wrapper: fresh });
    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    await passPoll();
    expect(statusReads(fetchMock)).toBeGreaterThan(1);
  });

  it("polls while a reply streams", async () => {
    startChat("streaming-session", "streaming", []);
    const fetchMock = serveIdleStatus();

    renderHook(() => useChatSessionStatus("streaming-session"), {
      wrapper: fresh,
    });

    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    await passPoll();
    expect(statusReads(fetchMock)).toBeGreaterThan(1);
  });

  it("keeps polling while its host renders more often than it polls", async () => {
    startChat("busy-session", "input", []);
    const fetchMock = jest.spyOn(global, "fetch").mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            is_processing: false,
            current_stream: null,
            has_startable_input: false,
            has_active_subagents: true,
            latest_response_id: null,
            approvals_version: "",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
    );

    const { rerender } = renderHook(
      () => useChatSessionStatus("busy-session"),
      {
        wrapper: fresh,
      }
    );
    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    for (let step = 0; step < 5; step++) {
      rerender();
      await act(async () => {
        await jest.advanceTimersByTimeAsync(500);
      });
    }
    expect(statusReads(fetchMock)).toBeGreaterThan(1);
  });

  it("polls while server status reports is_processing and stops once idle", async () => {
    startChat("processing-session", "input", []);
    let processing = true;
    const fetchMock = jest.spyOn(global, "fetch").mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            is_processing: processing,
            current_stream: null,
            has_startable_input: false,
            has_active_subagents: false,
            latest_response_id: null,
            approvals_version: "",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
    );

    renderHook(() => useChatSessionStatus("processing-session"), {
      wrapper: fresh,
    });

    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    processing = false;
    await passPoll();
    const afterIdleRead = statusReads(fetchMock);
    expect(afterIdleRead).toBeGreaterThan(1);
    await passPoll();
    expect(statusReads(fetchMock)).toBe(afterIdleRead);
  });

  it("reloads when its key is mutated", async () => {
    startChat("mutated-session", "input", []);
    const fetchMock = serveIdleStatus();

    const { result } = renderHook(
      () => {
        useChatSessionStatus("mutated-session");
        return useSWRConfig().mutate;
      },
      { wrapper: fresh }
    );
    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    await act(async () => {
      await result.current(SWR_KEYS.chatSessionStatus("mutated-session"));
    });
    expect(statusReads(fetchMock)).toBe(2);
  });

  it("polls for the agents list while a shown request waits, as for the queue", async () => {
    startChat("agents-session", "input", [request("a", 1)]);
    const fetchMock = serveIdleStatus();

    renderHook(() => useChatSubagents("agents-session"), { wrapper: fresh });

    await waitFor(() => expect(statusReads(fetchMock)).toBe(1));
    await passPoll();
    expect(statusReads(fetchMock)).toBeGreaterThan(1);
  });
});

describe("useSendChatMessageFromURL", () => {
  const toolConfiguration: ToolConfigurationHandle = {
    stateOf: () => null,
    setToolState: jest.fn(),
    toggleToolState: jest.fn(),
    clearPreferredTool: jest.fn(),
    preferredToolId: null,
    preferredAction: null,
    disabledToolIds: [],
    isIntegrationEnabled: () => true,
    allowed: null,
    approvalMode: "default",
    setApprovalMode: jest.fn(),
    ready: true,
    optionsLoaded: true,
    filters: {
      selectedSources: null,
      documentSets: [],
      tags: [],
      timeRange: null,
    },
    setFilters: jest.fn(),
    handOffTo: jest.fn(),
    handOffToNewChatWith: jest.fn(),
  };

  test("a send-on-load query naming tags waits for them and applies them", async () => {
    const fetchMock = jest.fn(async (input: RequestInfo | URL) => {
      const body =
        String(input) === SWR_KEYS.tags
          ? { tags: [{ tag_key: "team", tag_value: "eng", source: "web" }] }
          : [];
      return new Response(JSON.stringify(body), { status: 200 });
    });
    global.fetch = fetchMock;
    const onSubmit = jest.fn();

    renderHook(() =>
      useSendChatMessageFromURL({
        onSubmit,
        toolConfiguration,
      })
    );

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    const requested = fetchMock.mock.calls.map(([input]) => String(input));
    expect(requested).toContain(SWR_KEYS.tags);
    expect(requested).not.toContain(SWR_KEYS.documentSets);
    const update = jest.mocked(toolConfiguration.setFilters).mock.calls[0]![0];
    expect(
      update(toolConfiguration.filters).tags.map((tag) => tag.tag_value)
    ).toEqual(["eng"]);
  });

  test("only the embedding extension, not a frame inside the page, can send a prompt", async () => {
    mockSearchParams = new URLSearchParams();
    global.fetch = jest.fn(async () => new Response("[]", { status: 200 }));
    const extension = document.createElement("iframe");
    const preview = document.createElement("iframe");
    document.body.append(extension, preview);
    const parent = Object.getOwnPropertyDescriptor(window, "parent");
    Object.defineProperty(window, "parent", {
      configurable: true,
      value: extension.contentWindow,
    });
    const onSubmit = jest.fn();
    function send(source: Window | null, prompt: string) {
      window.dispatchEvent(
        new MessageEvent("message", {
          source,
          origin: "chrome-extension://abc",
          data: {
            type: SUBMIT_MESSAGE_TYPES.PAGE_CHANGE,
            href: `${window.location.origin}${window.location.pathname}?user-prompt=${prompt}&send-on-load=true`,
          },
        })
      );
    }
    try {
      renderHook(() =>
        useSendChatMessageFromURL({
          onSubmit,
          toolConfiguration,
        })
      );

      await act(async () => send(preview.contentWindow, "leak"));
      await act(async () => send(extension.contentWindow, "hello"));

      await waitFor(() => expect(onSubmit).toHaveBeenCalled());
      expect(onSubmit.mock.calls.map(([message]) => message.message)).toEqual([
        "hello",
      ]);
    } finally {
      if (parent) Object.defineProperty(window, "parent", parent);
      extension.remove();
      preview.remove();
    }
  });
});

describe("usePublishedFiles", () => {
  function answer(packets: Packet[]): Message {
    return {
      nodeId: 2,
      messageId: 2,
      type: "assistant",
      message: "",
      files: [],
      packets,
      toolCall: null,
      parentNodeId: null,
    };
  }

  function setAnswer(packets: Packet[]) {
    useChatSessionStore
      .getState()
      .updateSessionMessageTree(
        "files-session",
        new Map([[2, answer(packets)]])
      );
  }

  const publishEnd: Packet = {
    placement: { turn_index: 0, tab_index: 0 },
    obj: {
      type: PacketType.PUBLISH_FILES_END,
      files: [
        {
          file_id: "file-1",
          name: "report.md",
          title: null,
          path: "/w/report.md",
          display_path: "/w/report.md",
          size: 10,
          mime_type: "text/markdown",
          artifact_id: "artifact-1",
          version: 1,
          thumbnail_file_id: null,
          chat_id: null,
        },
      ],
      error: null,
    },
  };

  it("keeps the same files until a packet publishes a file", () => {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: "files-session",
    });
    useChatSessionStore.getState().createSession("files-session");
    setAnswer([publishEnd]);
    const { result, rerender } = renderHook(() => usePublishedFiles("current"));
    const first = result.current;
    expect(first.map((file) => file.file_id)).toEqual(["file-1"]);

    setAnswer([
      publishEnd,
      {
        placement: { turn_index: 1, tab_index: 0 },
        obj: { type: PacketType.MESSAGE_DELTA, content: "Done" },
      },
    ]);
    rerender();
    expect(result.current).toBe(first);
  });
});

describe("useJumpToLatestReason", () => {
  const SESSION = "jump-session";

  function setReply(packets: Packet[]) {
    const node = (
      nodeId: number,
      type: Message["type"],
      parentNodeId: number | null
    ): Message => ({
      nodeId,
      messageId: nodeId,
      type,
      message: "",
      files: [],
      packets: type === "assistant" ? packets : [],
      toolCall: null,
      parentNodeId,
      latestChildNodeId: type === "user" ? 2 : null,
    });
    useChatSessionStore.getState().updateSessionMessageTree(
      SESSION,
      new Map([
        [1, node(1, "user", null)],
        [2, node(2, "assistant", 1)],
      ])
    );
  }

  const delta = (content: string): Packet => ({
    placement: { turn_index: 0, tab_index: 0 },
    obj: { type: PacketType.MESSAGE_DELTA, content },
  });

  beforeEach(() => {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: SESSION,
    });
    useChatSessionStore
      .getState()
      .createSession(SESSION, { chatState: "streaming" });
    setReply([delta("Hello")]);
  });

  it("names nothing while the button is hidden", () => {
    setReply([request("a", 1)]);
    const { result } = renderHook(() => useJumpToLatestReason(false));
    expect(result.current).toBeNull();
  });

  it("names a waiting approval until this client decides it", () => {
    setReply([request("a", 1), question("q", 2)]);
    const { result, rerender } = renderHook(() => useJumpToLatestReason(true));
    expect(result.current).toBe("approval");

    act(() => useToolRequestUi.getState().recordStatus("a", "approved"));
    rerender();
    expect(result.current).toBe("question");
  });

  it("leaves a background agent's question out of typed input", () => {
    setReply([question("agent", 1, "Researcher"), question("root", 2)]);
    const { result } = renderHook(() => useWaitingQuestionIds());
    expect(result.current).toEqual(["root"]);
  });

  it("names a new answer once the run ends with output after the scroll", () => {
    const { result, rerender } = renderHook(
      ({ visible }) => useJumpToLatestReason(visible),
      { initialProps: { visible: true } }
    );
    expect(result.current).toBeNull();

    act(() => setReply([delta("Hello"), delta(" world")]));
    rerender({ visible: true });
    expect(result.current).toBeNull();

    act(() => useChatSessionStore.getState().updateChatState(SESSION, "input"));
    rerender({ visible: true });
    expect(result.current).toBe("newAnswer");

    // Back at the end, then away again: nothing new since.
    rerender({ visible: false });
    rerender({ visible: true });
    expect(result.current).toBeNull();
  });

  it("does not call a final stop packet a new answer", () => {
    const { result } = renderHook(() => useJumpToLatestReason(true));
    act(() => {
      setReply([
        delta("Hello"),
        {
          placement: { turn_index: 0, tab_index: 0 },
          obj: { type: PacketType.STOP },
        },
      ]);
      useChatSessionStore.getState().updateChatState(SESSION, "input");
    });
    expect(result.current).toBeNull();
  });

  it.each([
    [StopReason.TIMED_OUT, "failed"],
    [StopReason.USER_CANCELLED, null],
    [StopReason.FINISHED, "done"],
  ])("records the terminal status for %s", (stop_reason, expected) => {
    setReply([
      delta("Hello"),
      {
        placement: { turn_index: 0, tab_index: 0 },
        obj: { type: PacketType.STOP, stop_reason },
      },
    ]);
    useChatSessionStore.getState().updateChatState(SESSION, "input");
    const session = useChatSessionStore.getState().sessions.get(SESSION);
    if (!session) throw new Error("Expected a chat session");
    expect(endedRunStatus(session)).toBe(expected);
  });

  it("keeps a rejected local send out of the followed run's status", () => {
    setReply([delta("Hello")]);
    const store = useChatSessionStore.getState();
    store.updateChatState(SESSION, "input");
    store.setUncaughtError(SESSION, {
      error: "A run is already active",
      affectsRunStatus: false,
    });
    const session = useChatSessionStore.getState().sessions.get(SESSION);
    if (!session) throw new Error("Expected a chat session");
    expect(endedRunStatus(session)).toBe("done");
  });

  it("names no new answer for output that loads into an idle chat", () => {
    useChatSessionStore.getState().updateChatState(SESSION, "input");
    const { result, rerender } = renderHook(() => useJumpToLatestReason(true));

    act(() => setReply([delta("Hello"), delta(" world")]));
    rerender();
    expect(result.current).toBeNull();
  });
});

describe("useOpenArtifactFromUrl", () => {
  const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
  const FILE: ChatArtifactFile = {
    file_id: "report-v1",
    name: "report.md",
    title: null,
    path: "/outputs/report.md",
    display_path: "report.md",
    size: 1,
    mime_type: "text/markdown",
    artifact_id: ARTIFACT_ID,
    version: 1,
    thumbnail_file_id: null,
    chat_id: "chat",
    access: "owner",
    library: null,
  };

  beforeEach(() => {
    jest
      .spyOn(global, "fetch")
      .mockImplementation(
        async () => new Response(JSON.stringify(FILE), { status: 200 })
      );
  });

  afterEach(() => {
    mockSearchParams = SEND_ON_LOAD_PARAMS;
    jest.restoreAllMocks();
  });

  test.each([
    ["names a version opens it pinned", "1", true],
    ["names no version follows the newest", null, false],
  ])("a URL that %s", async (_, version, pinned) => {
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: ARTIFACT_ID,
      ...(version ? { [SEARCH_PARAM_NAMES.ARTIFACT_VERSION]: version } : {}),
    });
    const openFile = jest.fn();
    renderHook(() => useOpenArtifactFromUrl("chat", openFile));
    await waitFor(() => expect(openFile).toHaveBeenCalledWith(FILE, pinned));
  });

  test("a new session opens a file of any chat", async () => {
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: ARTIFACT_ID,
    });
    const openFile = jest.fn();
    renderHook(() =>
      useOpenArtifactFromUrl(null, openFile, { newSession: true })
    );
    await waitFor(() => expect(openFile).toHaveBeenCalledWith(FILE, false));
  });

  test("a file that loads after a new session's first send opens in its chat", async () => {
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: ARTIFACT_ID,
    });
    const response = Promise.withResolvers<Response>();
    jest.mocked(global.fetch).mockReturnValueOnce(response.promise);
    const openFile = jest.fn();
    const { rerender } = renderHook(
      ({ chatId }: { chatId: string | null }) =>
        useOpenArtifactFromUrl(chatId, openFile, {
          newSession: chatId === null,
        }),
      {
        initialProps: { chatId: null as string | null },
        wrapper: ({ children }) => (
          <SWRConfig value={{ provider: () => new Map() }}>
            {children}
          </SWRConfig>
        ),
      }
    );
    rerender({ chatId: "first-send" });
    await act(async () => response.resolve(new Response(JSON.stringify(FILE))));
    await waitFor(() => expect(openFile).toHaveBeenCalledWith(FILE, false));
  });

  test("a file that does not load reports the failure and stops loading", async () => {
    jest
      .spyOn(global, "fetch")
      .mockImplementation(async () => new Response("{}", { status: 404 }));
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: "5c1e2f3a-2b1f-4c7e-8d6a-9f1e2d3c4b5a",
    });
    const openFile = jest.fn();
    const onFailed = jest.fn();
    const { result } = renderHook(() =>
      useOpenArtifactFromUrl(null, openFile, { newSession: true, onFailed })
    );
    expect(result.current).toBe(true);
    await waitFor(() => expect(onFailed).toHaveBeenCalled());
    expect(result.current).toBe(false);
    expect(openFile).not.toHaveBeenCalled();
  });

  test("a page that is not a new session waits for the file's chat", async () => {
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: ARTIFACT_ID,
    });
    const openFile = jest.fn();
    const cache = new Map<string, { data?: unknown }>();
    renderHook(() => useOpenArtifactFromUrl(null, openFile), {
      wrapper: ({ children }) => (
        <SWRConfig value={{ provider: () => cache }}>{children}</SWRConfig>
      ),
    });
    // The response is in, so the hook had the file and did not open it.
    await waitFor(() =>
      expect(cache.get(SWR_KEYS.chatArtifact(ARTIFACT_ID, null))?.data).toEqual(
        FILE
      )
    );
    expect(openFile).not.toHaveBeenCalled();
  });

  test("a cached response of an earlier visit waits for the newest version", async () => {
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: ARTIFACT_ID,
    });
    const newer = { ...FILE, file_id: "report-v2", version: 2 };
    jest
      .spyOn(global, "fetch")
      .mockImplementation(
        async () => new Response(JSON.stringify(newer), { status: 200 })
      );
    const cache = new Map([
      [SWR_KEYS.chatArtifact(ARTIFACT_ID, null), { data: FILE }],
    ]);
    const openFile = jest.fn();
    renderHook(() => useOpenArtifactFromUrl("chat", openFile), {
      wrapper: ({ children }) => (
        <SWRConfig value={{ provider: () => cache }}>{children}</SWRConfig>
      ),
    });
    await waitFor(() => expect(openFile).toHaveBeenCalledWith(newer, false));
    expect(openFile).toHaveBeenCalledTimes(1);
  });

  test("a cached response of an earlier visit stays shut when the reload fails", async () => {
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: ARTIFACT_ID,
    });
    jest.spyOn(global, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({ detail: "Not found" }), {
          status: 404,
        })
    );
    const cache = new Map<string, { data?: unknown; error?: unknown }>([
      [SWR_KEYS.chatArtifact(ARTIFACT_ID, null), { data: FILE }],
    ]);
    const openFile = jest.fn();
    renderHook(() => useOpenArtifactFromUrl("chat", openFile), {
      wrapper: ({ children }) => (
        <SWRConfig value={{ provider: () => cache, shouldRetryOnError: false }}>
          {children}
        </SWRConfig>
      ),
    });
    await waitFor(() =>
      expect(
        cache.get(SWR_KEYS.chatArtifact(ARTIFACT_ID, null))?.error
      ).toBeDefined()
    );
    expect(openFile).not.toHaveBeenCalled();
  });

  test.each([
    ["../x", null],
    [ARTIFACT_ID, "x"],
    [ARTIFACT_ID, "1.5"],
  ])(
    "an artifact %s at version %s that no link names makes no request",
    async (artifactId, version) => {
      mockSearchParams = new URLSearchParams({
        [SEARCH_PARAM_NAMES.ARTIFACT_ID]: artifactId,
        ...(version ? { [SEARCH_PARAM_NAMES.ARTIFACT_VERSION]: version } : {}),
      });
      const openFile = jest.fn();
      renderHook(() => useOpenArtifactFromUrl("chat", openFile));
      await act(async () => {});
      expect(global.fetch).not.toHaveBeenCalled();
      expect(openFile).not.toHaveBeenCalled();
    }
  );
});

describe("useComposerHistory", () => {
  const entry = (nodeId: number, message: string): ComposerHistoryEntry => ({
    nodeId,
    message,
    mentions: [],
  });
  const draft = { message: "draft", mentions: [] };

  function renderComposerHistory(history: ComposerHistoryEntry[]) {
    const inputRef = { current: document.createElement("div") };
    const setMessage = jest.fn();
    const hook = renderHook(
      ({ history }) =>
        useComposerHistory({
          scope: "chat",
          history,
          composed: draft,
          setMessage,
          inputRef,
        }),
      { initialProps: { history } }
    );
    return { ...hook, setMessage };
  }

  it("keeps the held draft when another version of the chat shows", () => {
    const { result, rerender, setMessage } = renderComposerHistory([
      entry(1, "first"),
      entry(2, "second"),
    ]);
    act(() => result.current.recall("previous"));
    expect(result.current.heldDraft).toEqual(draft);

    rerender({ history: [entry(1, "first"), entry(3, "other version")] });
    expect(result.current.heldDraft).toEqual(draft);

    act(() => result.current.recall("next"));
    expect(setMessage).toHaveBeenLastCalledWith("draft", []);
    expect(result.current.heldDraft).toBeNull();
  });

  it("keeps the held draft when the user loads, and drops it for another chat", () => {
    const setMessage = jest.fn();
    const inputRef = { current: document.createElement("div") };
    const { result, rerender } = renderHook(
      ({ scope }) =>
        useComposerHistory({
          scope,
          scopeBeforeUser: "chat",
          history: [entry(1, "first")],
          composed: draft,
          setMessage,
          inputRef,
        }),
      { initialProps: { scope: "chat" } }
    );
    act(() => result.current.recall("previous"));

    rerender({ scope: "user:chat" });
    expect(result.current.heldDraft).toEqual(draft);

    rerender({ scope: "other user:chat" });
    expect(result.current.heldDraft).toBeNull();
  });

  it("ends recall on a text change other than its own", () => {
    const { result, setMessage } = renderComposerHistory([
      entry(1, "first"),
      entry(2, "second"),
    ]);
    // The composer reports each text change, also the ones that recall makes.
    setMessage.mockImplementation(() => result.current.markEdited());
    act(() => result.current.recall("previous"));
    act(() => result.current.recall("previous"));
    expect(setMessage).toHaveBeenLastCalledWith("first", []);
    expect(result.current.heldDraft).toEqual(draft);

    act(() => result.current.markEdited());
    expect(result.current.heldDraft).toBeNull();
  });
});

describe("useSpawnedSubagents", () => {
  const realFetch = global.fetch;

  afterEach(() => {
    global.fetch = realFetch;
    mockSearchParams = SEND_ON_LOAD_PARAMS;
  });

  function sharedWrapper({ children }: { children: React.ReactNode }) {
    return (
      <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
        <SharedChatContext.Provider value={true}>
          {children}
        </SharedChatContext.Provider>
      </SWRConfig>
    );
  }

  it("resolves agents from the shared chat instead of a retained owned chat", async () => {
    const sharedChatId = "shared-session";
    const ownedChatId = "owned-session";
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.SHARED_CHAT_ID]: sharedChatId,
    });
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: ownedChatId,
    });

    const sharedAgent = {
      id: "shared-agent-id",
      path: "/root/researcher",
      status: "complete",
      stopped_by_user: false,
      started_at: null,
      latest_run_id: 10,
      stream_id: null,
      activity_tool: null,
      model: null,
      duration_seconds: 3,
    };
    const ownedAgent = { ...sharedAgent, id: "owned-agent-id" };

    global.fetch = jest.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === SWR_KEYS.sharedChatStatus(sharedChatId)) {
        return new Response(
          JSON.stringify({ is_processing: false, latest_message_id: 1 }),
          { status: 200 }
        );
      }
      if (url === SWR_KEYS.chatSessionAgents(sharedChatId, true)) {
        return new Response(JSON.stringify([sharedAgent]), { status: 200 });
      }
      if (url === SWR_KEYS.chatSessionStatus(ownedChatId)) {
        return new Response(
          JSON.stringify({
            has_active_subagents: false,
            latest_response_id: 1,
          }),
          { status: 200 }
        );
      }
      if (url === SWR_KEYS.chatSessionAgents(ownedChatId)) {
        return new Response(JSON.stringify([ownedAgent]), { status: 200 });
      }
      return new Response("Not found", { status: 404 });
    });

    const { result } = renderHook(() => useSpawnedSubagents(["researcher"]), {
      wrapper: sharedWrapper,
    });

    await waitFor(() =>
      expect(result.current.agents[0]?.id).toBe("shared-agent-id")
    );
    expect(result.current.available).toBe(true);
  });

  it("resolves agents from the shared chat when no owned chat is open", async () => {
    const sharedChatId = "shared-session-only";
    mockSearchParams = new URLSearchParams({
      [SEARCH_PARAM_NAMES.SHARED_CHAT_ID]: sharedChatId,
    });
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: null,
    });

    const sharedAgent = {
      id: "shared-only-agent-id",
      path: "/root/helper",
      status: "complete",
      stopped_by_user: false,
      started_at: null,
      latest_run_id: 11,
      stream_id: null,
      activity_tool: null,
      model: null,
      duration_seconds: 2,
    };

    global.fetch = jest.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === SWR_KEYS.sharedChatStatus(sharedChatId)) {
        return new Response(
          JSON.stringify({ is_processing: false, latest_message_id: 2 }),
          { status: 200 }
        );
      }
      if (url === SWR_KEYS.chatSessionAgents(sharedChatId, true)) {
        return new Response(JSON.stringify([sharedAgent]), { status: 200 });
      }
      return new Response("Not found", { status: 404 });
    });

    const { result } = renderHook(() => useSpawnedSubagents(["helper"]), {
      wrapper: sharedWrapper,
    });

    await waitFor(() =>
      expect(result.current.agents[0]?.id).toBe("shared-only-agent-id")
    );
    expect(result.current.available).toBe(true);
  });
});

describe("useCompactionCheckOnReturn", () => {
  const endedAt = Date.parse("2026-12-19T10:00:00Z");
  afterEach(() => jest.useRealTimers());

  function longAnswerTree() {
    return upsertMessages(
      new Map(),
      [
        {
          nodeId: 1,
          messageId: 1,
          parentNodeId: null,
          type: "user",
          message: "Question",
          files: [],
          toolCall: null,
          packets: [],
        },
        {
          nodeId: 2,
          messageId: 2,
          parentNodeId: 1,
          type: "assistant",
          message: "A long answer",
          files: [],
          toolCall: null,
          packets: [],
          // The answer streamed for two minutes after 5 s of processing.
          timeSent: new Date(endedAt - 120_000).toISOString(),
          processingDurationSeconds: 5,
        },
      ],
      true
    );
  }

  function focusAt(time: number) {
    jest.setSystemTime(time);
    act(() => window.dispatchEvent(new Event("focus")));
  }

  function applySavedPage(sessionId: string) {
    const page = {
      approvals_version: 0,
      packets: [],
      published_files: null,
    } as unknown as BackendChatSession;
    act(() =>
      useChatSessionStore
        .getState()
        .applyLoadedSession(sessionId, page, startChatLoad(undefined), {
          messageTree: longAnswerTree(),
        })
    );
  }

  /** A chat that saw its response end at `endedAt` and shows now. */
  function settledChat(sessionId: string) {
    jest.useFakeTimers({ now: endedAt });
    jest.mocked(loadCompactionMarks).mockClear();
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: sessionId,
    });
    useChatSessionStore.getState().createSession(sessionId, {
      chatState: "streaming",
      messageTree: longAnswerTree(),
    });
    renderHook(() => useCompactionCheckOnReturn(true));
    act(() =>
      useChatSessionStore.getState().updateChatState(sessionId, "input")
    );
  }

  it("waits the delay after a response that it saw end", () => {
    jest.useFakeTimers({ now: endedAt });
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: "chat",
    });
    useChatSessionStore.getState().createSession("chat", {
      chatState: "streaming",
      messageTree: longAnswerTree(),
    });
    renderHook(() => useCompactionCheckOnReturn(true));

    act(() => useChatSessionStore.getState().updateChatState("chat", "input"));
    focusAt(endedAt + 10_000);
    expect(loadCompactionMarks).not.toHaveBeenCalled();

    focusAt(endedAt + COMPACTION_CHECK_DELAY_MS);
    expect(loadCompactionMarks).toHaveBeenCalledWith("chat");
  });

  it("waits the delay after a background chat settles or an idle chat loads a page", () => {
    jest.useFakeTimers({ now: endedAt });
    jest.mocked(loadCompactionMarks).mockClear();
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: "open",
    });
    const store = useChatSessionStore.getState();
    store.createSession("open", { chatState: "input" });
    store.createSession("background", {
      chatState: "streaming",
      messageTree: longAnswerTree(),
    });
    store.createSession("idle", {
      chatState: "input",
      messageTree: longAnswerTree(),
    });
    renderHook(() => useCompactionCheckOnReturn(true));

    // The background chat ends while another chat shows.
    act(() => store.updateChatState("background", "input"));
    act(() => store.setCurrentSession("background"));
    focusAt(endedAt + 10_000);

    // The idle chat applies a saved page without a state change.
    jest.setSystemTime(endedAt + 20_000);
    applySavedPage("idle");
    act(() => store.setCurrentSession("idle"));
    focusAt(endedAt + 30_000);

    expect(loadCompactionMarks).not.toHaveBeenCalled();
  });

  it("does not count a local change, such as feedback, as saved state", () => {
    settledChat("feedback");

    jest.setSystemTime(endedAt + COMPACTION_CHECK_DELAY_MS + 10_000);
    act(() =>
      useChatSessionStore
        .getState()
        .updateSessionMessageTree("feedback", longAnswerTree())
    );
    focusAt(endedAt + COMPACTION_CHECK_DELAY_MS + 20_000);

    expect(loadCompactionMarks).toHaveBeenCalledWith("feedback");
  });

  it("times the retry of a failed check from its start", async () => {
    settledChat("failed");
    let finish: (loaded: boolean) => void = () => {};
    jest
      .mocked(loadCompactionMarks)
      .mockImplementationOnce(
        () => new Promise((resolve) => (finish = resolve))
      );
    const checkAt = endedAt + COMPACTION_CHECK_DELAY_MS;
    focusAt(checkAt);
    expect(loadCompactionMarks).toHaveBeenCalledTimes(1);

    jest.setSystemTime(checkAt + 30_000);
    await act(async () => finish(false));
    focusAt(checkAt + COMPACTION_CHECK_DELAY_MS);

    expect(loadCompactionMarks).toHaveBeenCalledTimes(2);
  });
});

describe("useNewChatRightPanelReset", () => {
  const FILE: ChatArtifactFile = {
    file_id: "linked-v1",
    name: "linked.md",
    title: null,
    path: "/outputs/linked.md",
    display_path: "linked.md",
    size: 1,
    mime_type: "text/markdown",
    artifact_id: "linked-artifact",
    version: 1,
    thumbnail_file_id: null,
    chat_id: "other-chat",
    access: "owner",
    library: null,
  };
  const newChatPanelMode = () =>
    useChatSessionStore.getState().newChatRightPanel.mode;

  /** Opens `FILE` on the new-chat page, as a link to it does. */
  function expectLinkedFileToOpen() {
    act(() =>
      useChatSessionStore
        .getState()
        .updateCurrentRightPanel(openCardFileAction(FILE, []))
    );
    expect(newChatPanelMode()).not.toBe("closed");
  }

  beforeEach(() => {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: null,
    });
    useChatSessionStore.getState().takeNewChatRightPanel();
  });

  test("a file opened on the new-chat page closes when the user leaves the page", () => {
    const { rerender } = renderHook(
      ({ onNewSession }) => useNewChatRightPanelReset(onNewSession),
      { initialProps: { onNewSession: true } }
    );
    expectLinkedFileToOpen();
    // An agent or project page also has no session, and shows this panel.
    rerender({ onNewSession: false });
    expect(newChatPanelMode()).toBe("closed");
  });

  test("a file opened on the new-chat page closes on another New chat", () => {
    const { result } = renderHook(() => {
      useNewChatRightPanelReset(true);
      return useAppPosition();
    });
    expectLinkedFileToOpen();
    act(() => result.current.openNewSession());
    expect(newChatPanelMode()).toBe("closed");
  });

  test("a file opened on the new-chat page closes when a kept page hides it", () => {
    let shown = true;
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <KeptPage shown={shown}>{children}</KeptPage>
    );
    const { rerender } = renderHook(() => useNewChatRightPanelReset(true), {
      wrapper,
    });
    expectLinkedFileToOpen();
    // Settings shows; the hidden page keeps its new-chat URL.
    shown = false;
    rerender();
    expect(newChatPanelMode()).toBe("closed");
  });
});
