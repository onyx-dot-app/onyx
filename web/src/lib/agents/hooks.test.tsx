import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import { usePinChatAgent, usePinnedAgents } from "@/lib/agents/hooks";
import { pinAgents } from "@/lib/agents/svc";
import { useUser } from "@/providers/UserProvider";
import type { UserResolution } from "@/providers/UserProvider";
import type { MinimalAgent } from "@/lib/agents/types";
import type { ChatSession } from "@/app/app/types";

const agents = [
  { id: 1, name: "One" },
  { id: 2, name: "Two" },
  { id: 3, name: "Three" },
] as unknown as MinimalAgent[];

jest.mock("swr", () => ({
  __esModule: true,
  default: () => ({
    data: agents,
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  }),
  useSWRConfig: () => ({ mutate: jest.fn() }),
}));
jest.mock("@/providers/UserProvider", () => ({ useUser: jest.fn() }));
jest.mock("@/lib/agents/svc", () => ({ pinAgents: jest.fn() }));

function signedIn(userResolution: UserResolution, pinned: number[]) {
  jest.mocked(useUser).mockReturnValue({
    user:
      userResolution === "resolved"
        ? { preferences: { pinned_assistants: pinned } }
        : null,
    userResolution,
    refreshUser: jest.fn(),
  } as unknown as ReturnType<typeof useUser>);
}

beforeEach(() => jest.mocked(pinAgents).mockReset());

describe("usePinnedAgents", () => {
  it("writes nothing while /api/me is unavailable, so saved pins stay", async () => {
    signedIn("unavailable", []);
    const { result } = renderHook(() => usePinnedAgents());

    expect(result.current.canWritePins).toBe(false);
    await act(() => result.current.togglePinnedAgent(agents[1]!, true));
    expect(pinAgents).not.toHaveBeenCalled();
  });

  it("writes the full list once the user's pins are in", async () => {
    signedIn("resolved", [1]);
    const { result } = renderHook(() => usePinnedAgents());

    expect(result.current.canWritePins).toBe(true);
    await act(() => result.current.togglePinnedAgent(agents[1]!, true));
    expect(pinAgents).toHaveBeenCalledWith([1, 2]);
  });
});

describe("usePinChatAgent", () => {
  it("keeps the saved pins when a chat waits for /api/me to recover", async () => {
    signedIn("unavailable", []);
    const { result, rerender } = renderHook(() => usePinChatAgent());

    await act(() => result.current({ persona_id: 3 } as ChatSession));
    expect(pinAgents).not.toHaveBeenCalled();

    signedIn("resolved", [1, 2]);
    rerender();

    await waitFor(() => expect(pinAgents).toHaveBeenCalledTimes(1));
    expect(pinAgents).toHaveBeenCalledWith([1, 2, 3]);
  });
});
