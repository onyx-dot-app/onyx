// Only `fetch` is faked: the settlement, its retries and its polls are real.
import type { BackendChatSession, Message } from "@/app/app/types";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  recoverChatSession,
  settleChatSession,
} from "@/lib/chat/settleChatSession";

const errorMessage = "Check again";
const IDLE = { is_processing: false, current_stream: null };
const SAVED = {
  chat_session_id: "session",
  description: "Chat",
  messages: [
    { message_id: 1, message_type: "user", message: "Question" },
    {
      message_id: 2,
      message_type: "assistant",
      message: "The whole answer",
      parent_message: 1,
      response_status: "complete",
    },
  ].map((message) => ({ files: [], citations: null, ...message })),
  packets: [[]],
  is_processing: false,
  current_stream: null,
} as unknown as BackendChatSession;

type Answer = "away" | "gateway" | "back" | "expired";
let server: Answer;
let requests: string[];

function chat() {
  return useChatSessionStore.getState().sessions.get("session")!;
}

function lostAnswer(): Map<number, Message> {
  const base = { files: [], toolCall: null, packets: [] };
  return new Map<number, Message>([
    [
      1,
      {
        ...base,
        nodeId: 1,
        messageId: 1,
        type: "user",
        message: "Question",
        parentNodeId: null,
        childrenNodeIds: [2],
        latestChildNodeId: 2,
      },
    ],
    [
      2,
      {
        ...base,
        nodeId: 2,
        messageId: 2,
        type: "error",
        message: "The whole",
        errorMessage: "network error",
        streamLost: true,
        parentNodeId: 1,
      },
    ],
  ]);
}

function settle() {
  return settleChatSession({
    sessionId: "session",
    controller: chat().abortController,
    errorMessage,
  });
}

beforeEach(() => {
  jest.useFakeTimers();
  jest.spyOn(Math, "random").mockReturnValue(0.5);
  jest.spyOn(console, "error").mockImplementation(() => {});
  server = "away";
  requests = [];
  global.fetch = jest.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    requests.push(url);
    if (server === "away") throw new TypeError("Failed to fetch");
    if (server === "gateway") return new Response("<html>", { status: 502 });
    if (server === "expired")
      return new Response(
        JSON.stringify({
          error_code: "SESSION_EXPIRED",
          detail: "Session expired",
        }),
        { status: 403 }
      );
    return new Response(JSON.stringify(url.endsWith("/status") ? IDLE : SAVED));
  });
  useChatSessionStore.setState({
    sessions: new Map(),
    currentSessionId: "session",
  });
  useChatSessionStore.getState().createSession("session", {
    chatState: "streaming",
    messageTree: lostAnswer(),
    sendAcknowledged: Promise.resolve({ stream_id: 9, response_ids: [2] }),
  });
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test.each(["away", "gateway"] as const)(
  "an answer that ended while the server was %s shows its saved text and frees the input",
  async (outage) => {
    server = outage;
    const settled = settle();
    await jest.advanceTimersByTimeAsync(10_000);
    expect(chat().chatState).toBe("streaming");
    expect(chat().uncaughtError).toBeNull();

    server = "back";
    await jest.advanceTimersByTimeAsync(25_000);
    await settled;
    expect(chat().chatState).toBe("input");
    expect(chat().uncaughtError).toBeNull();
    const answers = [...chat().messageTree.values()].filter(
      ({ type }) => type !== "user"
    );
    expect(answers).toEqual([
      expect.objectContaining({
        type: "assistant",
        message: "The whole answer",
      }),
    ]);
  }
);

test("a server that stays away ends in the check-again state", async () => {
  const settled = settle();
  await jest.advanceTimersByTimeAsync(65_000);
  await settled;
  expect(chat().chatState).toBe("unconfirmed");
  expect(chat().uncaughtError).toEqual({ error: errorMessage });
});

test("an expired session is not asked again", async () => {
  server = "expired";
  const settled = settle();
  await jest.advanceTimersByTimeAsync(1000);
  await settled;
  expect(chat().chatState).toBe("unconfirmed");
  expect(requests).toEqual([expect.stringMatching(/\/status$/)]);
});

test("overlapping checks of an unconfirmed chat share one, and other states start none", async () => {
  server = "back";
  await recoverChatSession("session", errorMessage);
  expect(requests).toEqual([]);

  useChatSessionStore.getState().updateSessionData("session", {
    chatState: "unconfirmed",
    uncaughtError: { error: errorMessage },
  });
  const first = recoverChatSession("session", errorMessage);
  expect(recoverChatSession("session", errorMessage)).toBe(first);
  await jest.advanceTimersByTimeAsync(3000);
  await first;
  expect(chat().chatState).toBe("input");
  expect(chat().uncaughtError).toBeNull();
});
