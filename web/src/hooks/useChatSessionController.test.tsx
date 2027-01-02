import { StrictMode } from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { ReadonlyURLSearchParams } from "next/navigation";
import useChatSessionController from "@/hooks/useChatSessionController";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { BackendChatSession, Message } from "@/app/app/types";
import {
  fetchSettledChatSession,
  waitForChatResponseEnd,
} from "@/lib/chat/sessionReadiness";
import {
  patchMessageToBeLatest,
  processRawChatHistory,
  resumeStream,
} from "@/app/app/services/lib";
import {
  refreshChatSession,
  settleChatSession,
} from "@/lib/chat/settleChatSession";
import { stopChatSession } from "@/lib/chat/stopChatSession";
import { deferred } from "@tests/setup/test-utils";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { ChatSessionStatus } from "@/lib/chat/types";
import { RIGHT_PANEL_SOURCES_TAB } from "@/lib/chat/rightPanel";

jest.mock("next-intl", () => ({
  ...jest.requireActual("next-intl"),
  useTranslations: () => (key: string) =>
    key === "checkFailed"
      ? "Reload this chat before sending another message."
      : key,
}));
jest.mock("@/providers/IncognitoProvider", () => ({
  useIncognito: () => ({
    setIncognitoEnabled: jest.fn(),
    setIncognitoSessionId: jest.fn(),
  }),
}));
jest.mock("@/app/app/services/lib", () => ({
  processRawChatHistory: jest.fn(),
  nameChatSession: jest.fn(),
  patchMessageToBeLatest: jest.fn(),
  resumeStream: jest.fn(),
}));
jest.mock("@/lib/chat/sessionReadiness", () => ({
  CHAT_STATUS_POLL_MS: 0,
  readChatSessionStatus: jest.fn(async () => ({
    is_processing: false,
    current_stream: null,
    has_startable_input: false,
    approvals_version: "0",
    has_active_subagents: false,
    latest_response_id: null,
  })),
  waitForChatResponseEnd: jest.fn(),
  fetchSettledChatSession: jest.fn(),
}));

function backendSession(busy: boolean): BackendChatSession {
  return {
    chat_session_id: "session",
    description: "Existing chat",
    messages: [],
    packets: [],
    is_processing: busy,
    current_stream: null,
  } as unknown as BackendChatSession;
}

/** Serves a session load; status and pending-message reads get their own bodies. */
function serveSession(session: BackendChatSession) {
  jest.mocked(global.fetch).mockImplementation(async (url) => {
    const path = String(url);
    const status: ChatSessionStatus = {
      is_processing: Boolean(session.is_processing || session.current_stream),
      current_stream: session.current_stream ?? null,
      has_startable_input: false,
      approvals_version: "0",
      has_active_subagents: false,
      latest_response_id: null,
      latest_response_status: null,
    };
    const body =
      path === SWR_KEYS.pendingChatMessages("session")
        ? []
        : path === SWR_KEYS.chatSessionStatus("session")
          ? status
          : session;
    return new Response(JSON.stringify(body));
  });
}

function mountController(wrapper?: typeof StrictMode) {
  return renderHook(
    ({ sessionId }: { sessionId: string }) =>
      useChatSessionController({
        existingChatSessionId: sessionId,
        searchParams: new ReadonlyURLSearchParams(),
        setCurrentMessageFiles: jest.fn(),
        chatSessionIdRef: { current: null },
        loadedIdSessionRef: { current: null },
        chatInputBarRef: { current: null },
        isInitialLoad: { current: true },
        submitOnLoadPerformed: { current: false },
        refreshChatSessions: jest.fn(),
        onSubmit: jest.fn(),
      }),
    { initialProps: { sessionId: "session" }, wrapper }
  );
}

beforeEach(() => {
  jest.mocked(processRawChatHistory).mockImplementation(() => new Map());
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
  jest.spyOn(global, "fetch");
  serveSession(backendSession(true));
  jest.mocked(fetchSettledChatSession).mockResolvedValue(backendSession(false));
});

afterEach(() => {
  jest.restoreAllMocks();
  jest.clearAllMocks();
});

/** Holds each history load open; the test resolves them in any order. */
function holdHistoryLoads() {
  const loads: {
    signal: AbortSignal | undefined;
    response: ReturnType<typeof deferred<Response>>;
  }[] = [];
  jest.mocked(global.fetch).mockImplementation(async (url, init) => {
    if (!String(url).startsWith("/api/chat/get-chat-session/"))
      return new Response(JSON.stringify(null));
    const response = deferred<Response>();
    loads.push({ signal: init?.signal ?? undefined, response });
    return response.promise;
  });
  return loads;
}

test("a running chat does not show the failed load of the chat before it", async () => {
  // GET get-chat-session of the other chat fails
  jest.mocked(global.fetch).mockImplementation(async (url) => {
    if (String(url).startsWith("/api/chat/get-chat-session/other"))
      throw new TypeError("Failed to fetch");
    return new Promise<Response>(() => {});
  });
  const log = jest.spyOn(console, "error").mockImplementation(() => {});
  useChatSessionStore.getState().createSession("session", {
    chatState: "streaming",
    isLoaded: true,
  });
  const { result, rerender } = mountController();
  rerender({ sessionId: "other" });
  await waitFor(() =>
    expect(result.current.sessionFetchError?.type).toBe("unknown")
  );
  rerender({ sessionId: "session" });
  await waitFor(() => expect(result.current.sessionFetchError).toBeNull());
  log.mockRestore();
});

test("an upload does not discard history or start a stream reader", async () => {
  const loads = holdHistoryLoads();
  mountController();
  await waitFor(() => expect(loads).toHaveLength(1));
  act(() =>
    useChatSessionStore.getState().updateChatState("session", "uploading")
  );
  await act(async () => {
    loads[0]!.response.resolve(
      new Response(JSON.stringify(backendSession(false)))
    );
  });
  expect(processRawChatHistory).toHaveBeenCalledTimes(1);
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("uploading");
  expect(fetchSettledChatSession).not.toHaveBeenCalled();
});

function branchedChat() {
  const question: Message = {
    type: "user",
    nodeId: 1,
    messageId: 1,
    parentNodeId: null,
    childrenNodeIds: [2, 3],
    latestChildNodeId: 2,
    message: "Question",
    files: [],
    packets: [],
    toolCall: null,
  };
  const answer: Message = {
    ...question,
    type: "assistant",
    nodeId: 2,
    messageId: 2,
    parentNodeId: 1,
    childrenNodeIds: [],
    latestChildNodeId: null,
  };
  return new Map<number, Message>([
    [1, question],
    [2, answer],
    [3, { ...answer, nodeId: 3, messageId: 3 }],
  ]);
}

test("a branch selection during reopen keeps the selection and loads saved tool options", async () => {
  const store = useChatSessionStore.getState();
  const options = {
    allowed: null,
    preferred: null,
    internal_search_filters: null,
  };
  store.createSession("session", {
    isLoaded: true,
    toolOptions: { ...options, allowed: [] },
    messageTree: branchedChat(),
  });
  const loads = holdHistoryLoads();
  const { result } = mountController();
  await waitFor(() => expect(loads).toHaveLength(1));
  jest.mocked(patchMessageToBeLatest).mockResolvedValueOnce(new Response());
  await act(async () => result.current.onMessageSelection(3));
  await act(async () => {
    loads[0]!.response.resolve(
      new Response(
        JSON.stringify({
          ...backendSession(false),
          tool_options: options,
        })
      )
    );
  });
  const session = useChatSessionStore.getState().sessions.get("session");
  expect(session?.toolOptions).toEqual(options);
  expect(session?.messageTree.get(1)?.latestChildNodeId).toBe(3);
  expect(session?.historyLoad).toBeNull();
  expect(loads).toHaveLength(1);
});

test("refreshes respect a branch selection before and during its save", async () => {
  const tree = branchedChat();
  jest.mocked(processRawChatHistory).mockReturnValue(tree);
  const loads = holdHistoryLoads();
  const { result } = mountController();
  await waitFor(() => expect(loads).toHaveLength(1));
  await act(async () => {
    loads[0]!.response.resolve(
      new Response(JSON.stringify(backendSession(false)))
    );
  });
  const stale = deferred<BackendChatSession>();
  const save = deferred<Response>();
  jest.mocked(fetchSettledChatSession).mockReturnValueOnce(stale.promise);
  jest.mocked(patchMessageToBeLatest).mockReturnValueOnce(save.promise);
  const first = refreshChatSession("session", "failed");
  act(() => result.current.onMessageSelection(3));
  await act(async () => {
    stale.resolve(backendSession(false));
    await first;
  });
  expect(processRawChatHistory).toHaveBeenCalledTimes(1);
  const next = refreshChatSession("session", "failed");
  expect(fetchSettledChatSession).toHaveBeenCalledTimes(1);
  await act(async () => {
    jest
      .mocked(processRawChatHistory)
      .mockReturnValue(
        useChatSessionStore.getState().sessions.get("session")!.messageTree
      );
    save.resolve(new Response());
    await next;
  });
  expect(fetchSettledChatSession).toHaveBeenCalledTimes(2);
  expect(
    useChatSessionStore.getState().sessions.get("session")?.messageTree.get(1)
      ?.latestChildNodeId
  ).toBe(3);
});

test("only the latest load of the same chat can publish its history", async () => {
  const loads = holdHistoryLoads();
  const earlier = mountController();
  await waitFor(() => expect(loads).toHaveLength(1));
  mountController();
  await waitFor(() => expect(loads).toHaveLength(2));
  await act(async () => {
    loads[0]!.response.resolve(
      new Response(JSON.stringify(backendSession(false)))
    );
  });
  expect(processRawChatHistory).not.toHaveBeenCalled();
  earlier.unmount();
  expect(
    useChatSessionStore.getState().sessions.get("session")?.historyLoad?.signal
  ).toBe(loads[1]!.signal);
  await act(async () => {
    loads[1]!.response.resolve(
      new Response(JSON.stringify(backendSession(false)))
    );
  });
  expect(processRawChatHistory).toHaveBeenCalledTimes(1);
});

test("a StrictMode remount consumes the document preload only once", async () => {
  const loads = holdHistoryLoads();
  mountController(StrictMode);
  await waitFor(() => expect(loads).toHaveLength(1));
  expect(loads[0]!.signal?.aborted).toBe(false);
  await act(async () => {
    loads[0]!.response.resolve(
      new Response(JSON.stringify(backendSession(false)))
    );
  });
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.historyLoad
    ).toBeNull()
  );
  expect(processRawChatHistory).toHaveBeenCalledTimes(1);
});

test("opening a chat requests only its history", async () => {
  mountController();
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.historyLoad
    ).toBeNull()
  );
  await act(async () => {});
  expect(
    jest
      .mocked(global.fetch)
      .mock.calls.filter(([url]) => String(url).includes("/projects/"))
  ).toEqual([]);
});

test("switching chats cancels the earlier history load", async () => {
  const loads = holdHistoryLoads();
  const view = mountController();
  await waitFor(() => expect(loads).toHaveLength(1));
  view.rerender({ sessionId: "other" });
  await waitFor(() => expect(loads).toHaveLength(2));
  expect(loads[0]!.signal?.aborted).toBe(true);
  expect(loads[1]!.signal?.aborted).toBe(false);
  const { sessions } = useChatSessionStore.getState();
  expect(sessions.get("session")?.historyLoad).toBeNull();
  expect(sessions.get("other")?.historyLoad?.signal).toBe(loads[1]!.signal);
});

test("a send supersedes a history load without leaving the chat loading", async () => {
  const loads = holdHistoryLoads();
  mountController();
  await waitFor(() => expect(loads).toHaveLength(1));
  const store = useChatSessionStore.getState();
  act(() => {
    store.setAbortController("session", new AbortController());
    store.updateChatState("session", "loading");
  });
  await act(async () => {
    loads[0]!.response.resolve(
      new Response(JSON.stringify(backendSession(false)))
    );
  });
  expect(processRawChatHistory).not.toHaveBeenCalled();
  expect(useChatSessionStore.getState().sessions.get("session")).toMatchObject({
    historyLoad: null,
    chatState: "loading",
  });
});

test("reloaded setup stays busy until execution and history are settled", async () => {
  const idle = deferred<null>();
  const history = deferred<BackendChatSession>();
  jest.mocked(waitForChatResponseEnd).mockReturnValue(idle.promise);
  jest.mocked(fetchSettledChatSession).mockReturnValue(history.promise);
  mountController();
  await waitFor(() =>
    expect(waitForChatResponseEnd).toHaveBeenCalledWith("session", undefined)
  );
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("streaming");
  await act(async () => idle.resolve(null));
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("streaming");
  await act(async () => history.resolve(backendSession(false)));
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("input");
});

test("failed readiness keeps sends blocked with reload instructions", async () => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  jest.mocked(waitForChatResponseEnd).mockRejectedValue(new Error("503"));
  mountController();
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.chatState
    ).toBe("unconfirmed")
  );
  expect(
    useChatSessionStore.getState().sessions.get("session")?.uncaughtError?.error
  ).toMatch(/Reload/);
  expect(fetchSettledChatSession).not.toHaveBeenCalled();
});

test("a late history refresh cannot release a newer request", async () => {
  const history = deferred<BackendChatSession>();
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  jest.mocked(fetchSettledChatSession).mockReturnValue(history.promise);
  mountController();
  await waitFor(() => expect(fetchSettledChatSession).toHaveBeenCalled());
  act(() => {
    const store = useChatSessionStore.getState();
    store.setAbortController("session", new AbortController());
    store.updateChatState("session", "cancelling");
  });
  await act(async () => history.resolve(backendSession(false)));
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("cancelling");
});

test("a resumed save error survives a failed readiness check and retry", async () => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  const reserved: Message = {
    nodeId: 42,
    messageId: 42,
    type: "assistant",
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
  };
  jest
    .mocked(processRawChatHistory)
    .mockImplementation(() => new Map([[42, { ...reserved }]]));
  serveSession({
    ...backendSession(true),
    current_stream: { stream_id: 42, response_ids: [42] },
  });
  jest.mocked(resumeStream).mockImplementation(async function* () {
    yield {
      error: "Response could not be saved",
      error_code: "RESPONSE_SAVE_ERROR",
      stack_trace: "save trace",
      is_retryable: true,
    };
    yield { stream_id: 42, next_cursor: 1, replay_complete: true };
  });
  jest
    .mocked(waitForChatResponseEnd)
    .mockRejectedValueOnce(new Error("503"))
    .mockResolvedValue(null);
  mountController();
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.chatState
    ).toBe("unconfirmed")
  );
  const session = useChatSessionStore.getState().sessions.get("session")!;
  expect(session.messageTree.get(42)).toMatchObject({
    type: "error",
    errorMessage: "Response could not be saved",
    errorCode: "RESPONSE_SAVE_ERROR",
  });
  expect(session.messageTree.get(42)?.packets).toEqual([]);
  await act(async () => {
    await settleChatSession({
      sessionId: "session",
      controller: session.abortController,
      errorMessage: "Reload this chat before sending another message.",
    });
  });
  const recovered = useChatSessionStore.getState().sessions.get("session")!;
  expect(recovered.chatState).toBe("input");
  expect(recovered.messageTree.get(42)).toMatchObject({
    type: "error",
    errorMessage: "Response could not be saved",
    errorCode: "RESPONSE_SAVE_ERROR",
    isRetryable: true,
    stackTrace: "save trace",
  });
});

test("a resumed stream keeps updating its session while another chat is selected", async () => {
  const nextPacket = deferred<void>();
  const finish = deferred<void>();
  const reserved: Message = {
    nodeId: 42,
    messageId: 42,
    type: "assistant",
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
  };
  jest
    .mocked(processRawChatHistory)
    .mockImplementation(() => new Map([[42, { ...reserved }]]));
  serveSession({
    ...backendSession(true),
    current_stream: { stream_id: 42, response_ids: [42] },
  });
  jest.mocked(resumeStream).mockImplementation(async function* () {
    await nextPacket.promise;
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: "Research continues" },
    };
    yield { stream_id: 42, next_cursor: 1, replay_complete: true };
    await finish.promise;
  });
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  const mounted = mountController();
  await waitFor(() => expect(resumeStream).toHaveBeenCalled());
  mounted.unmount();
  act(() => {
    const store = useChatSessionStore.getState();
    store.createSession("other-session");
    store.setCurrentSession("other-session");
  });
  await act(async () => nextPacket.resolve());
  expect(useChatSessionStore.getState().currentSessionId).toBe("other-session");
  expect(
    useChatSessionStore.getState().sessions.get("session")?.messageTree.get(42)
      ?.packetCount
  ).toBe(1);
  mountController();
  expect(resumeStream).toHaveBeenCalledTimes(1);
  await act(async () => finish.resolve());
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.chatState
    ).toBe("input")
  );
});

test("a reload replays the current stream into the rows it names, from its start", async () => {
  const finish = deferred<void>();
  const answer: Message = {
    nodeId: 42,
    messageId: 42,
    type: "assistant",
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
  };
  jest
    .mocked(processRawChatHistory)
    .mockImplementation(() => new Map([[42, { ...answer }]]));
  const store = useChatSessionStore.getState();
  store.createSession("session");
  store.updateSessionData("session", {
    messageTree: new Map([
      [
        42,
        {
          ...answer,
          packets: [
            {
              placement: { turn_index: 0, tab_index: 0 },
              obj: { type: "message_delta", content: "Paused" },
            },
          ],
          replay: { streamId: 42, cursor: 5 },
        },
      ],
    ]),
  });
  serveSession({
    ...backendSession(true),
    current_stream: { stream_id: 900, response_ids: [42] },
  });
  jest.mocked(resumeStream).mockImplementation(async function* () {
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: "Continued" },
    };
    yield { stream_id: 900, next_cursor: 1, replay_complete: true };
    await finish.promise;
  });
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  const mounted = mountController();
  try {
    await waitFor(() =>
      expect(
        useChatSessionStore
          .getState()
          .sessions.get("session")
          ?.messageTree.get(42)
      ).toMatchObject({ replay: { streamId: 900, cursor: 1 }, packetCount: 1 })
    );
    expect(resumeStream).toHaveBeenCalledWith(
      "session",
      900,
      0,
      expect.any(AbortSignal)
    );
  } finally {
    await act(async () => finish.resolve());
    mounted.unmount();
  }
});

test("a reload keeps the Sources on the answer they showed", async () => {
  window.sessionStorage.clear();
  const answer = (
    nodeId: number,
    parentNodeId: number | null,
    childNodeId: number | null = null
  ): Message => ({
    nodeId,
    messageId: nodeId,
    type: "assistant",
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId,
    childrenNodeIds: childNodeId === null ? [] : [childNodeId],
    latestChildNodeId: childNodeId,
  });
  jest.mocked(processRawChatHistory).mockImplementation(
    () =>
      new Map([
        [1, answer(1, null, 2)],
        [2, answer(2, 1)],
      ])
  );
  const store = useChatSessionStore.getState();
  store.createSession("session", { incognito: false });
  store.setCurrentSession("session");
  // An answer from this tab keeps its temporary node ID
  store.updateSessionData("session", {
    messageTree: new Map([[-5, { ...answer(-5, null), messageId: 1 }]]),
  });
  store.updateCurrentSelectedNodeForDocDisplay(-5);
  store.updateCurrentRightPanel({
    type: "showTab",
    tabId: RIGHT_PANEL_SOURCES_TAB,
  });
  serveSession(backendSession(false));

  // Each reload starts with an empty store
  for (const _reload of [1, 2]) {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: null,
    });
    const mounted = mountController();
    await waitFor(() =>
      expect(
        useChatSessionStore.getState().sessions.get("session")?.messageTree.size
      ).toBe(2)
    );
    await waitFor(() =>
      expect(
        useChatSessionStore.getState().sessions.get("session")?.historyLoad
      ).toBeNull()
    );
    const session = useChatSessionStore.getState().sessions.get("session");
    expect(session?.rightPanel.activeId).toBe(RIGHT_PANEL_SOURCES_TAB);
    expect(session?.selectedNodeIdForDocDisplay).toBe(1);
    mounted.unmount();
  }
});

test("opening a saved chat that ends in an error from a new chat loads its history", async () => {
  const saved = (
    nodeId: number,
    type: Message["type"],
    parentNodeId: number | null,
    childNodeId: number | null
  ): Message => ({
    nodeId,
    messageId: nodeId,
    type,
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId,
    childrenNodeIds: childNodeId === null ? [] : [childNodeId],
    latestChildNodeId: childNodeId,
  });
  jest.mocked(processRawChatHistory).mockImplementation(
    () =>
      new Map([
        [1, saved(1, "system", null, 2)],
        [2, saved(2, "user", 1, 3)],
        [3, saved(3, "assistant", 2, 4)],
        [4, saved(4, "user", 3, 5)],
        [5, saved(5, "error", 4, null)],
      ])
  );
  serveSession(backendSession(false));
  // The input opens when the load ends, so the tree must be there by then.
  let chainWhenLoaded: (number | null | undefined)[] | null = null;
  let wasFetching = false;
  const unsubscribe = useChatSessionStore.subscribe((state) => {
    const session = state.sessions.get("session");
    if (session?.historyLoad) wasFetching = true;
    else if (session && wasFetching && chainWhenLoaded === null)
      chainWhenLoaded = getLatestMessageChain(session.messageTree).map(
        (m) => m.messageId
      );
  });
  // Mounted with no loaded session, as after the new-chat page
  mountController();
  await waitFor(() => expect(chainWhenLoaded).not.toBeNull());
  unsubscribe();
  expect(chainWhenLoaded).toEqual([2, 3, 4, 5]);
});

test("returning after a disconnected Stop releases a now-idle session", async () => {
  const store = useChatSessionStore.getState();
  store.createSession("session");
  store.updateChatState("session", "cancelling");
  useChatSessionStore
    .getState()
    .sessions.get("session")
    ?.abortController.abort();
  serveSession(backendSession(false));
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  mountController();
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.chatState
    ).toBe("input")
  );
});

test.each([false, true])(
  "reopening an unconfirmed send recovers despite failed acknowledgement (busy: %s)",
  async (busy) => {
    const store = useChatSessionStore.getState();
    store.createSession("session");
    const acknowledgement = Promise.reject(new TypeError("Connection lost"));
    void acknowledgement.catch(() => {});
    const question: Message = {
      nodeId: 1,
      type: "user",
      message: "Keep this failed question",
      files: [],
      packets: [],
      toolCall: null,
      parentNodeId: null,
      latestChildNodeId: 2,
    };
    const failure: Message = {
      ...question,
      nodeId: 2,
      type: "error",
      message: "The send was rejected",
      parentNodeId: 1,
      latestChildNodeId: null,
      isRetryable: true,
    };
    store.updateSessionData("session", {
      chatState: "unconfirmed",
      sendAcknowledged: acknowledgement,
      messageTree: new Map([
        [1, question],
        [2, failure],
      ]),
    });
    serveSession(backendSession(busy));
    jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
    mountController();
    await waitFor(() =>
      expect(
        useChatSessionStore.getState().sessions.get("session")?.chatState
      ).toBe("input")
    );
    expect(waitForChatResponseEnd).toHaveBeenCalledWith("session", undefined);
    expect(fetchSettledChatSession).toHaveBeenCalledWith("session");
    expect(
      useChatSessionStore.getState().sessions.get("session")?.messageTree
    ).toEqual(
      new Map([
        [1, question],
        [2, failure],
      ])
    );
  }
);

test.each([
  { busy: false, aborted: false },
  { busy: true, aborted: false },
  { busy: false, aborted: true },
  { busy: true, aborted: true },
])(
  "incognito recovery preserves local content (busy: $busy, aborted: $aborted)",
  async ({ busy, aborted }) => {
    const idle = deferred<null>();
    const question: Message = {
      nodeId: -101,
      messageId: 1,
      type: "user",
      message: "Keep this private question",
      files: [],
      packets: [],
      toolCall: null,
      parentNodeId: null,
      latestChildNodeId: -102,
    };
    const answer: Message = {
      ...question,
      nodeId: -102,
      messageId: 2,
      type: "assistant",
      message: "Keep this private answer",
      parentNodeId: -101,
      latestChildNodeId: null,
    };
    const localMessages = new Map([
      [-101, question],
      [-102, answer],
    ]);
    const store = useChatSessionStore.getState();
    store.createSession("session", { incognito: true });
    if (aborted)
      useChatSessionStore
        .getState()
        .sessions.get("session")!
        .abortController.abort();
    store.updateSessionData("session", {
      chatState: aborted ? "streaming" : "unconfirmed",
      messageTree: localMessages,
    });
    serveSession({ ...backendSession(busy), incognito: true });
    jest.mocked(processRawChatHistory).mockReturnValue(
      new Map([
        [1, { ...question, nodeId: 1, latestChildNodeId: 2, message: "" }],
        [2, { ...answer, nodeId: 2, parentNodeId: 1, message: "" }],
      ])
    );
    jest.mocked(waitForChatResponseEnd).mockReturnValue(idle.promise);
    mountController();
    await waitFor(() =>
      expect(waitForChatResponseEnd).toHaveBeenCalledWith("session", undefined)
    );
    expect(
      useChatSessionStore.getState().sessions.get("session")?.messageTree
    ).toEqual(localMessages);
    await act(async () => idle.resolve(null));
    const recovered = useChatSessionStore.getState().sessions.get("session")!;
    expect(recovered.chatState).toBe("input");
    expect(recovered.messageTree.size).toBe(2);
    expect(
      getLatestMessageChain(recovered.messageTree).map(
        (message) => message.message
      )
    ).toEqual([question.message, answer.message]);
    expect(recovered.messageTree.get(-101)).toBe(question);
    expect(recovered.messageTree.get(-102)).toEqual({
      ...answer,
      packets: [
        { placement: { turn_index: 0, tab_index: 0 }, obj: { type: "stop" } },
      ],
      packetCount: 1,
    });
    // Reads look for a parked answer and for approval changes; local content
    // that holds no approval request stays.
    expect(fetchSettledChatSession).toHaveBeenCalled();
  }
);

test.each([
  { hasLocalResponse: false, knownIds: true },
  { hasLocalResponse: true, knownIds: true },
  { hasLocalResponse: false, knownIds: false },
  { hasLocalResponse: true, knownIds: false },
])(
  "incognito replay reconciles saved IDs with local nodes (retained response: $hasLocalResponse, known IDs: $knownIds)",
  async ({ hasLocalResponse, knownIds }) => {
    const finish = deferred<void>();
    const question: Message = {
      nodeId: -101,
      messageId: knownIds ? 1 : undefined,
      type: "user",
      message: "Private question",
      files: [],
      packets: [],
      toolCall: null,
      parentNodeId: -3,
      childrenNodeIds: hasLocalResponse ? [-142] : [],
      latestChildNodeId: hasLocalResponse ? -142 : null,
    };
    const answer: Message = {
      ...question,
      nodeId: -142,
      messageId: knownIds ? 42 : undefined,
      type: "assistant",
      message: "Private partial answer",
      parentNodeId: question.nodeId,
      childrenNodeIds: [],
      latestChildNodeId: null,
      packets: knownIds
        ? [
            {
              placement: { turn_index: 0, tab_index: 0 },
              obj: { type: "message_delta", content: "Private partial answer" },
            },
          ]
        : [],
      replay: knownIds ? { streamId: 42, cursor: 1 } : undefined,
    };
    const root: Message = {
      ...question,
      nodeId: -3,
      messageId: -3,
      type: "system",
      message: "",
      parentNodeId: null,
      childrenNodeIds: [question.nodeId],
      latestChildNodeId: question.nodeId,
    };
    const localMessages = new Map([
      [root.nodeId, root],
      [question.nodeId, question],
    ]);
    if (hasLocalResponse) localMessages.set(answer.nodeId, answer);
    const store = useChatSessionStore.getState();
    store.createSession("session", { incognito: true });
    store.updateSessionData("session", {
      chatState: "unconfirmed",
      messageTree: localMessages,
    });
    serveSession({
      ...backendSession(true),
      incognito: true,
      current_stream: { stream_id: 42, response_ids: [42] },
    });
    jest.mocked(processRawChatHistory).mockReturnValue(
      new Map([
        [
          30,
          {
            ...root,
            nodeId: 30,
            messageId: 30,
            childrenNodeIds: [1],
            latestChildNodeId: 1,
          },
        ],
        [
          1,
          {
            ...question,
            nodeId: 1,
            messageId: 1,
            parentNodeId: 30,
            message: "",
            childrenNodeIds: [42],
            latestChildNodeId: 42,
          },
        ],
        [
          42,
          {
            ...answer,
            nodeId: 42,
            messageId: 42,
            parentNodeId: 1,
            message: "",
            packets: [],
            replay: undefined,
          },
        ],
      ])
    );
    jest.mocked(resumeStream).mockImplementation(async function* () {
      yield {
        placement: { turn_index: 0, tab_index: 0 },
        obj: { type: "message_delta", content: " recovered" },
      };
      yield { stream_id: 42, next_cursor: 2, replay_complete: true };
      await finish.promise;
    });
    jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
    const mounted = mountController();
    try {
      await waitFor(() =>
        expect(resumeStream).toHaveBeenCalledWith(
          "session",
          42,
          hasLocalResponse && knownIds ? 1 : 0,
          expect.any(AbortSignal)
        )
      );
      const messages = useChatSessionStore
        .getState()
        .sessions.get("session")!.messageTree;
      expect(messages.size).toBe(3);
      const chain = getLatestMessageChain(messages);
      expect(chain.map((message) => message.nodeId)).toEqual([
        -101,
        hasLocalResponse ? -142 : 42,
      ]);
      expect(chain[0]?.message).toBe(question.message);
      expect(chain[1]).toMatchObject({
        messageId: 42,
        replay: { streamId: 42, cursor: 2 },
        packetCount: hasLocalResponse && knownIds ? 2 : 1,
      });
      expect(chain[1]?.packets.at(-1)?.obj).toEqual({
        type: "message_delta",
        content: " recovered",
      });
      expect(answer.replay?.cursor).toBe(knownIds ? 1 : undefined);
      expect(answer.packets).toHaveLength(knownIds ? 1 : 0);
    } finally {
      await act(async () => finish.resolve());
      mounted.unmount();
    }
  }
);

test("recovery replay does not mutate retained local messages", async () => {
  const finish = deferred<void>();
  const previousAnswer: Message = {
    nodeId: 42,
    messageId: 42,
    type: "assistant",
    message: "Previously displayed answer",
    files: [],
    packets: [],
    packetCount: 3,
    toolCall: null,
    parentNodeId: null,
    latestChildNodeId: 43,
  };
  const failure: Message = {
    ...previousAnswer,
    nodeId: 43,
    type: "error",
    parentNodeId: 42,
    latestChildNodeId: null,
  };
  const localMessages = new Map([
    [42, previousAnswer],
    [43, failure],
  ]);
  const store = useChatSessionStore.getState();
  store.createSession("session");
  store.updateSessionData("session", {
    chatState: "unconfirmed",
    messageTree: localMessages,
  });
  serveSession({
    ...backendSession(true),
    current_stream: { stream_id: 42, response_ids: [42] },
  });
  jest.mocked(resumeStream).mockImplementation(async function* () {
    await finish.promise;
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "stop" },
    };
    yield { stream_id: 42, next_cursor: 1, replay_complete: true };
  });
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  mountController();
  try {
    await waitFor(() => expect(resumeStream).toHaveBeenCalled());
    expect(previousAnswer.message).toBe("Previously displayed answer");
    expect(previousAnswer.packetCount).toBe(3);
    expect(localMessages.get(42)).toBe(previousAnswer);
  } finally {
    await act(async () => finish.resolve());
  }
});

test("Stop targets a reloaded multi-model stream without replay", async () => {
  const idle = deferred<null>();
  const question: Message = {
    nodeId: 41,
    messageId: 41,
    type: "user",
    message: "Compare answers",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
  };
  const responses: Message[] = [42, 43].map((id) => ({
    ...question,
    nodeId: id,
    messageId: id,
    type: "assistant",
    message: "",
    parentNodeId: question.nodeId,
  }));
  jest
    .mocked(processRawChatHistory)
    .mockImplementation(
      () =>
        new Map(
          [question, ...responses].map((message) => [message.nodeId, message])
        )
    );
  serveSession({
    ...backendSession(true),
    // Rows that this load does not have, so nothing can replay.
    current_stream: { stream_id: question.nodeId, response_ids: [44, 45] },
  });
  jest.mocked(waitForChatResponseEnd).mockReturnValue(idle.promise);
  mountController();
  await waitFor(() => expect(waitForChatResponseEnd).toHaveBeenCalled());
  expect(resumeStream).not.toHaveBeenCalled();
  let stopping: ReturnType<typeof stopChatSession> | undefined;
  act(() => {
    stopping = stopChatSession("session", "Check failed");
  });
  await waitFor(() =>
    expect(global.fetch).toHaveBeenCalledWith(
      "/api/chat/stop-chat-session/session",
      expect.objectContaining({ method: "POST" })
    )
  );
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("cancelling");
  await act(async () => {
    idle.resolve(null);
    await stopping;
  });
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("input");
});

test("Stop targets the replay response and waits for its incognito tail", async () => {
  const finish = deferred<void>();
  jest.spyOn(Promise, "withResolvers").mockImplementation(() => {
    throw new Error("Promise.withResolvers is unavailable");
  });
  const reserved: Message = {
    nodeId: 42,
    messageId: 42,
    type: "assistant",
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
  };
  jest
    .mocked(processRawChatHistory)
    .mockImplementation(() => new Map([[42, reserved]]));
  serveSession({
    ...backendSession(true),
    incognito: true,
    current_stream: { stream_id: 42, response_ids: [42] },
  });
  jest.mocked(resumeStream).mockImplementation(async function* () {
    await finish.promise;
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: "Final research output" },
    };
    yield { stream_id: 42, next_cursor: 1, replay_complete: true };
  });
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  mountController();
  await waitFor(() => expect(resumeStream).toHaveBeenCalled());
  let stopping: ReturnType<typeof stopChatSession> | undefined;
  act(() => {
    stopping = stopChatSession("session", "Check failed");
  });
  await waitFor(() =>
    expect(global.fetch).toHaveBeenCalledWith(
      "/api/chat/stop-chat-session/session",
      expect.objectContaining({ method: "POST" })
    )
  );
  expect(waitForChatResponseEnd).not.toHaveBeenCalled();
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("cancelling");
  await act(async () => {
    finish.resolve();
    await stopping;
  });
  const session = useChatSessionStore.getState().sessions.get("session");
  expect(session?.chatState).toBe("input");
  expect(session?.messageTree.get(42)?.packets).toEqual([
    expect.objectContaining({
      obj: { type: "message_delta", content: "Final research output" },
    }),
    expect.objectContaining({ obj: { type: "stop" } }),
  ]);
});

test("reopening with an aborted owner waits for its reader before recovery", async () => {
  const reader = deferred<void>();
  const store = useChatSessionStore.getState();
  store.createSession("session");
  useChatSessionStore
    .getState()
    .sessions.get("session")!
    .abortController.abort();
  const acknowledgement = Promise.reject(new TypeError("Connection lost"));
  void acknowledgement.catch(() => {});
  store.updateSessionData("session", {
    chatState: "unconfirmed",
    sendAcknowledged: acknowledgement,
    readerFinished: reader.promise,
  });
  serveSession(backendSession(false));
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  mountController();
  await waitFor(() => expect(processRawChatHistory).toHaveBeenCalled());
  expect(waitForChatResponseEnd).not.toHaveBeenCalled();
  expect(
    useChatSessionStore.getState().sessions.get("session")?.chatState
  ).toBe("unconfirmed");
  await act(async () => reader.resolve());
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.chatState
    ).toBe("input")
  );
});

test("an earlier Stop cannot release input while a replacement replay has unread packets", async () => {
  const oldReader = deferred<void>();
  const replayTail = deferred<void>();
  const store = useChatSessionStore.getState();
  store.createSession("session", { incognito: true });
  const controller = useChatSessionStore
    .getState()
    .sessions.get("session")!.abortController;
  store.updateSessionData("session", {
    chatState: "cancelling",
    sendAcknowledged: Promise.resolve({ stream_id: 42, response_ids: [42] }),
    readerFinished: oldReader.promise,
  });
  const stopping = settleChatSession({
    sessionId: "session",
    controller,
    errorMessage: "Check failed",
  });
  await Promise.resolve();
  controller.abort();
  const reserved: Message = {
    nodeId: 42,
    messageId: 42,
    type: "assistant",
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
  };
  jest
    .mocked(processRawChatHistory)
    .mockImplementation(() => new Map([[42, reserved]]));
  serveSession({
    ...backendSession(true),
    incognito: true,
    current_stream: { stream_id: 42, response_ids: [42] },
  });
  jest.mocked(resumeStream).mockImplementation(async function* () {
    await replayTail.promise;
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: "Unread tail" },
    };
    yield { stream_id: 42, next_cursor: 1, replay_complete: true };
  });
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  mountController();
  try {
    await waitFor(() => expect(resumeStream).toHaveBeenCalled());
    await act(async () => {
      oldReader.resolve();
      await stopping;
    });
    expect(waitForChatResponseEnd).not.toHaveBeenCalled();
    expect(
      useChatSessionStore.getState().sessions.get("session")?.chatState
    ).toBe("cancelling");
  } finally {
    await act(async () => replayTail.resolve());
  }
  await waitFor(() =>
    expect(
      useChatSessionStore.getState().sessions.get("session")?.chatState
    ).toBe("input")
  );
  expect(
    useChatSessionStore.getState().sessions.get("session")?.messageTree.get(42)
      ?.packets
  ).toEqual([
    expect.objectContaining({
      obj: { type: "message_delta", content: "Unread tail" },
    }),
    expect.objectContaining({ obj: { type: "stop" } }),
  ]);
});

test("restoration commits content with its cursor and retries only the retained prefix", async () => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  const boundary = deferred<void>();
  const finish = deferred<void>();
  const reserved: Message = {
    nodeId: 42,
    messageId: 42,
    type: "assistant",
    message: "",
    files: [],
    packets: [],
    toolCall: null,
    parentNodeId: null,
  };
  jest
    .mocked(processRawChatHistory)
    .mockImplementation(() => new Map([[42, { ...reserved }]]));
  serveSession({
    ...backendSession(true),
    incognito: true,
    current_stream: { stream_id: 42, response_ids: [42] },
  });
  jest
    .mocked(waitForChatResponseEnd)
    .mockRejectedValueOnce(new Error("Offline"));
  jest.mocked(resumeStream).mockImplementationOnce(async function* () {
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: "First" },
    };
    yield { stream_id: 42, next_cursor: 1, replay_complete: false };
    await boundary.promise;
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: " second" },
    };
    yield { stream_id: 42, next_cursor: 2, replay_complete: true };
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: " interrupted" },
    };
    throw new TypeError("Connection lost before cursor");
  });
  const firstMount = mountController();
  try {
    await waitFor(() => expect(resumeStream).toHaveBeenCalled());
    expect(
      useChatSessionStore
        .getState()
        .sessions.get("session")
        ?.messageTree.get(42)?.packets
    ).toEqual([]);
    await act(async () => boundary.resolve());
    await waitFor(() =>
      expect(
        useChatSessionStore.getState().sessions.get("session")?.chatState
      ).toBe("unconfirmed")
    );
    const retained = useChatSessionStore
      .getState()
      .sessions.get("session")!
      .messageTree.get(42)!;
    expect(retained).toMatchObject({
      replay: { streamId: 42, cursor: 2 },
      restoredPacketCount: 2,
      packetCount: 2,
    });
    expect(retained.packets.map((packet) => packet.obj)).toEqual([
      { type: "message_delta", content: "First" },
      { type: "message_delta", content: " second" },
    ]);
  } finally {
    firstMount.unmount();
    boundary.resolve();
  }
  jest.mocked(waitForChatResponseEnd).mockResolvedValue(null);
  jest.mocked(resumeStream).mockImplementationOnce(async function* () {
    yield {
      placement: { turn_index: 0, tab_index: 0 },
      obj: { type: "message_delta", content: " interrupted" },
    };
    yield { stream_id: 42, next_cursor: 3, replay_complete: true };
    await finish.promise;
  });
  const secondMount = mountController();
  try {
    await waitFor(() =>
      expect(resumeStream).toHaveBeenLastCalledWith(
        "session",
        42,
        2,
        expect.any(AbortSignal)
      )
    );
    const resumed = useChatSessionStore
      .getState()
      .sessions.get("session")!
      .messageTree.get(42)!;
    expect(resumed).toMatchObject({
      replay: { streamId: 42, cursor: 3 },
      packetCount: 3,
    });
    expect(resumed.packets.at(-1)?.obj).toEqual({
      type: "message_delta",
      content: " interrupted",
    });
  } finally {
    await act(async () => finish.resolve());
    secondMount.unmount();
  }
});

test.each([false, true])(
  "interrupted initial restoration retains its acknowledged prefix (network error: %s)",
  async (networkError) => {
    jest.spyOn(console, "error").mockImplementation(() => {});
    const idle = deferred<null>();
    const reserved: Message = {
      nodeId: 42,
      messageId: 42,
      type: "assistant",
      message: "",
      files: [],
      packets: [],
      toolCall: null,
      parentNodeId: null,
    };
    jest
      .mocked(processRawChatHistory)
      .mockImplementation(() => new Map([[42, { ...reserved }]]));
    serveSession({
      ...backendSession(true),
      incognito: true,
      current_stream: { stream_id: 42, response_ids: [42] },
    });
    jest.mocked(waitForChatResponseEnd).mockReturnValue(idle.promise);
    jest.mocked(resumeStream).mockImplementationOnce(async function* () {
      yield {
        placement: { turn_index: 0 },
        obj: { type: "message_delta", content: "Retained answer" },
      };
      yield { stream_id: 42, next_cursor: 1, replay_complete: false };
      yield {
        placement: { turn_index: 0 },
        obj: { type: "message_delta", content: "Unacknowledged tail" },
      };
      yield {
        error: "Unacknowledged error",
        stack_trace: "Unacknowledged trace",
        is_retryable: true,
      };
      if (networkError) throw new TypeError("Connection lost");
    });
    const view = mountController();
    try {
      await waitFor(() => expect(waitForChatResponseEnd).toHaveBeenCalled());
      const retained = useChatSessionStore
        .getState()
        .sessions.get("session")!
        .messageTree.get(42)!;
      expect(retained).toMatchObject({
        type: "assistant",
        replay: { streamId: 42, cursor: 1 },
        restoredPacketCount: 1,
        packetCount: 1,
      });
      expect(retained.errorMessage).toBeUndefined();
      expect(retained.packets.map((packet) => packet.obj)).toEqual([
        { type: "message_delta", content: "Retained answer" },
      ]);
      await act(async () => idle.resolve(null));
      const settled = useChatSessionStore.getState().sessions.get("session")!;
      expect(settled.chatState).toBe("input");
      expect(
        settled.messageTree.get(42)?.packets.map((packet) => packet.obj)
      ).toEqual([
        { type: "message_delta", content: "Retained answer" },
        { type: "stop" },
      ]);
    } finally {
      await act(async () => idle.resolve(null));
      view.unmount();
    }
  }
);

test.each([false, true])(
  "incognito failures close existing display content only after confirmed idle (content: %s)",
  async (hasContent) => {
    const idle = deferred<null>();
    const reserved: Message = {
      nodeId: 42,
      messageId: 42,
      type: "assistant",
      message: "",
      files: [],
      packets: [],
      toolCall: null,
      parentNodeId: null,
    };
    jest
      .mocked(processRawChatHistory)
      .mockImplementation(() => new Map([[42, { ...reserved }]]));
    serveSession({
      ...backendSession(true),
      incognito: true,
      current_stream: { stream_id: 42, response_ids: [42] },
    });
    jest.mocked(waitForChatResponseEnd).mockReturnValue(idle.promise);
    jest.mocked(resumeStream).mockImplementationOnce(async function* () {
      if (hasContent)
        yield {
          placement: { turn_index: 0 },
          obj: { type: "search_tool_start", is_internet_search: false },
        };
      yield {
        error: "Save failed",
        stack_trace: "Save failure trace",
        error_code: "RESPONSE_SAVE_ERROR",
        is_retryable: true,
      };
      yield { stream_id: 42, next_cursor: 1, replay_complete: true };
    });
    const view = mountController();
    try {
      await waitFor(() => expect(waitForChatResponseEnd).toHaveBeenCalled());
      const before = useChatSessionStore.getState().sessions.get("session")!;
      expect(before.chatState).toBe("streaming");
      expect(
        before.messageTree
          .get(42)
          ?.packets.some((packet) => packet.obj.type === "stop")
      ).toBe(false);
      await act(async () => idle.resolve(null));
      const after = useChatSessionStore.getState().sessions.get("session")!;
      expect(after.chatState).toBe("input");
      expect(after.messageTree.get(42)).toMatchObject({
        type: "error",
        errorMessage: "Save failed",
        errorCode: "RESPONSE_SAVE_ERROR",
        isRetryable: true,
      });
      if (hasContent) {
        expect(
          after.messageTree.get(42)?.packets.map((packet) => packet.obj)
        ).toEqual([
          { type: "search_tool_start", is_internet_search: false },
          { type: "stop" },
        ]);
      } else {
        expect(after.messageTree.get(42)?.packets).toEqual([]);
      }
    } finally {
      await act(async () => idle.resolve(null));
      view.unmount();
    }
  }
);

test.each([false, true])(
  "old initial history cannot adopt a new send owner (body pending: %s)",
  async (bodyPending) => {
    const response = deferred<Response>();
    const body = deferred<BackendChatSession>();
    jest.mocked(global.fetch).mockReturnValue(response.promise);
    mountController();
    await waitFor(() => expect(global.fetch).toHaveBeenCalled());
    if (bodyPending) {
      await act(async () =>
        response.resolve({ ok: true, json: () => body.promise } as Response)
      );
    }
    const controller = new AbortController();
    const acknowledgement = Promise.resolve({
      stream_id: 99,
      response_ids: [99],
    });
    const reader = Promise.resolve();
    const tree = new Map<number, Message>();
    act(() =>
      useChatSessionStore.getState().updateSessionData("session", {
        abortController: controller,
        chatState: "streaming",
        sendAcknowledged: acknowledgement,
        readerFinished: reader,
        messageTree: tree,
      })
    );
    const stale = {
      ...backendSession(true),
      current_stream: { stream_id: 42, response_ids: [42] },
    } as BackendChatSession;
    await act(async () => {
      if (bodyPending) body.resolve(stale);
      else response.resolve({ ok: true, json: async () => stale } as Response);
    });
    const current = useChatSessionStore.getState().sessions.get("session")!;
    expect(current.sendAcknowledged).toBe(acknowledgement);
    expect(current.readerFinished).toBe(reader);
    expect(current.messageTree).toBe(tree);
    expect(resumeStream).not.toHaveBeenCalled();
    expect(processRawChatHistory).not.toHaveBeenCalled();
  }
);
