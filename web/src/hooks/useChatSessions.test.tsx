import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import { ChatSessionSharedStatus, type ChatSession } from "@/app/app/types";
import useChatSessions from "@/hooks/useChatSessions";

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    isNewSession: () => true,
    chat: () => "old-pinned",
    agent: () => null,
  }),
}));
jest.mock("@/lib/agents/hooks", () => ({
  useAgents: () => ({ agents: [] }),
}));
jest.mock("@/lib/projects/hooks", () => ({
  useActiveProject: () => null,
}));

function chat(id: string, pinnedAt: string | null = null): ChatSession {
  return {
    id,
    name: id,
    persona_id: 0,
    time_created: "2026-12-01T00:00:00+00:00",
    time_updated: "2026-12-01T00:00:00+00:00",
    shared_status: ChatSessionSharedStatus.Private,
    project_id: null,
    current_alternate_model: "",
    current_temperature_override: null,
    current_reasoning_effort_override: null,
    pinned_at: pinnedAt,
  };
}

const PINNED_AT = "2026-12-30T11:00:00+00:00";
const RECENT = chat("recent");
const PINNED = chat("pinned", PINNED_AT);
// A pinned chat that no loaded page of the history has.
const OLD_PINNED = chat("old-pinned", PINNED_AT);

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

function ids(chats: ChatSession[]): string[] {
  return chats.map((session) => session.id);
}

describe("useChatSessions", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  test("Recents leaves out a pinned chat, and the pinned list has it", async () => {
    fetchMock.mockResolvedValueOnce(
      json({
        sessions: [PINNED, RECENT],
        has_more: false,
        pinned_sessions: [PINNED, OLD_PINNED],
      })
    );
    const { result } = renderHook(() => useChatSessions());
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(ids(result.current.recentChatSessions)).toEqual(["recent"]);
    expect(ids(result.current.pinnedChatSessions)).toEqual([
      "pinned",
      "old-pinned",
    ]);
    // The whole history still has the pinned chat, as the chat search reads it.
    expect(ids(result.current.chatSessions)).toEqual(["pinned", "recent"]);
    expect(result.current.currentChatSession?.id).toBe("old-pinned");
  });

  test("a response of an older API pins nothing", async () => {
    fetchMock.mockResolvedValueOnce(
      json({ sessions: [RECENT], has_more: false })
    );
    const { result } = renderHook(() => useChatSessions());
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(ids(result.current.recentChatSessions)).toEqual(["recent"]);
    expect(result.current.pinnedChatSessions).toEqual([]);
  });

  test("a pin moves the chat out of Recents at once and asks the server", async () => {
    fetchMock.mockResolvedValueOnce(
      json({ sessions: [RECENT], has_more: false, pinned_sessions: [] })
    );
    const { result } = renderHook(() => useChatSessions());
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    let answer: (response: Response) => void = () => {};
    fetchMock.mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        answer = resolve;
      })
    );
    let pin: Promise<void> = Promise.resolve();
    act(() => {
      pin = result.current.setChatSessionPinned(RECENT, true);
    });
    await waitFor(() =>
      expect(ids(result.current.pinnedChatSessions)).toEqual(["recent"])
    );
    expect(result.current.recentChatSessions).toEqual([]);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/chat/chat-session/recent/pin",
      { method: "PUT" }
    );

    fetchMock.mockResolvedValueOnce(
      json({
        sessions: [chat("recent", PINNED_AT)],
        has_more: false,
        pinned_sessions: [chat("recent", PINNED_AT)],
      })
    );
    await act(async () => {
      answer(new Response(null, { status: 200 }));
      await pin;
    });
    expect(ids(result.current.pinnedChatSessions)).toEqual(["recent"]);
    expect(result.current.recentChatSessions).toEqual([]);
  });

  test("a pin reads only the first loaded page again", async () => {
    const older = {
      ...chat("older"),
      time_updated: "2026-11-01T00:00:00+00:00",
    };
    fetchMock.mockImplementation(async (url) => {
      if (String(url).endsWith("/pin")) return new Response(null);
      return String(url).includes("before=")
        ? json({ sessions: [older], has_more: false })
        : json({ sessions: [RECENT], has_more: true, pinned_sessions: [] });
    });
    const { result } = renderHook(() => useChatSessions());
    await waitFor(() => expect(result.current.hasMore).toBe(true));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(ids(result.current.chatSessions)).toEqual(["recent", "older"]);

    const reads = () =>
      fetchMock.mock.calls
        .map(([url]) => String(url))
        .filter((url) => url.includes("get-user-chat-sessions"));
    const before = reads().length;
    await act(async () => {
      await result.current.setChatSessionPinned(older, true);
    });
    expect(reads().slice(before)).toEqual([
      "/api/chat/get-user-chat-sessions?page_size=50",
    ]);
  });

  test("a pin that the server refuses goes back and throws", async () => {
    fetchMock.mockResolvedValueOnce(
      json({ sessions: [RECENT], has_more: false, pinned_sessions: [] })
    );
    const { result } = renderHook(() => useChatSessions());
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    fetchMock
      .mockResolvedValueOnce(new Response(null, { status: 404 }))
      .mockResolvedValueOnce(
        json({ sessions: [RECENT], has_more: false, pinned_sessions: [] })
      );
    let failure: unknown;
    await act(async () => {
      try {
        await result.current.setChatSessionPinned(RECENT, true);
      } catch (error) {
        failure = error;
      }
    });
    expect(failure).toBeInstanceOf(Error);
    await waitFor(() =>
      expect(ids(result.current.recentChatSessions)).toEqual(["recent"])
    );
    expect(result.current.pinnedChatSessions).toEqual([]);
  });

  test("an unpin asks the server with DELETE and puts the chat back", async () => {
    fetchMock.mockResolvedValueOnce(
      json({ sessions: [PINNED], has_more: false, pinned_sessions: [PINNED] })
    );
    const { result } = renderHook(() => useChatSessions());
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    fetchMock
      .mockResolvedValueOnce(new Response(null, { status: 200 }))
      .mockResolvedValueOnce(
        json({
          sessions: [chat("pinned")],
          has_more: false,
          pinned_sessions: [],
        })
      );
    await act(async () => {
      await result.current.setChatSessionPinned(PINNED, false);
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/chat/chat-session/pinned/pin",
      { method: "DELETE" }
    );
    await waitFor(() =>
      expect(ids(result.current.recentChatSessions)).toEqual(["pinned"])
    );
    expect(result.current.pinnedChatSessions).toEqual([]);
  });
});
