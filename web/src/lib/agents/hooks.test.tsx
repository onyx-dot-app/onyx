import { act, deferred, renderHook } from "@tests/setup/test-utils";
import { SeedContext } from "@/lib/dev/hooks";
import { agents as examples } from "@/lib/dev/catalogExamples";
import {
  setAgentChip,
  useActiveAgent,
  useAgentChip,
  useAgents,
  useNewChatChipLifetime,
  usePinnedAgents,
  useSessionAgent,
} from "@/lib/agents/hooks";
import type { AgentUserState } from "@onyx-ai/shared/api";
import { pinAgents } from "@/lib/agents/svc";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useUser } from "@/providers/UserProvider";
import type { UserResolution } from "@/providers/UserProvider";
import type { MinimalAgent } from "@/lib/agents/types";

const agents = [
  { id: 1, name: "One" },
  { id: 2, name: "Two" },
  { id: 3, name: "Three" },
] as unknown as MinimalAgent[];

let mockStates: AgentUserState[] = [];
let mockStatesLoading = false;
const mockSwrMutate = jest.fn();
const mockSwrCache = new Map<string, { error?: unknown }>();

jest.mock("swr", () => ({
  ...jest.requireActual<typeof import("swr")>("swr"),
  __esModule: true,
  default: (key: string | null) => ({
    data:
      key === "/api/persona/states"
        ? mockStatesLoading
          ? undefined
          : mockStates
        : agents,
    error: undefined,
    isLoading: key === "/api/persona/states" && mockStatesLoading,
    mutate: jest.fn(),
  }),
  useSWRConfig: () => ({ mutate: mockSwrMutate, cache: mockSwrCache }),
}));
jest.mock("@/providers/UserProvider", () => ({ useUser: jest.fn() }));
jest.mock("@/lib/agents/svc", () => ({ pinAgents: jest.fn() }));

function signedIn(userResolution: UserResolution, pinned: number[]) {
  jest.mocked(useUser).mockReturnValue({
    user:
      userResolution === "resolved"
        ? { id: "user-1", preferences: { pinned_assistants: pinned } }
        : null,
    userResolution,
    refreshUser: jest.fn(),
  } as unknown as ReturnType<typeof useUser>);
}

beforeEach(() => {
  jest.mocked(pinAgents).mockReset();
  mockSwrMutate.mockReset();
  mockSwrCache.clear();
});

describe("usePinnedAgents", () => {
  it("writes nothing while /api/me is unavailable, so saved pins stay", async () => {
    signedIn("unavailable", []);
    const { result } = renderHook(() => usePinnedAgents());

    expect(result.current.canWritePins).toBe(false);
    await act(() => result.current.togglePinnedAgent(agents[1]!, true));
    expect(pinAgents).not.toHaveBeenCalled();
    // A reorder is a user action, so its refusal reaches the caller.
    await expect(
      result.current.updatePinnedAgents([agents[1]!])
    ).rejects.toThrow();
    expect(pinAgents).not.toHaveBeenCalled();
  });

  it("runs the writes one at a time, each on the newest list", async () => {
    signedIn("resolved", [1]);
    const first = deferred<number[]>();
    jest
      .mocked(pinAgents)
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce([]);
    const { result } = renderHook(() => usePinnedAgents());

    const writes: Promise<void>[] = [];
    act(() => {
      writes.push(result.current.togglePinnedAgent(agents[1]!, true));
    });
    act(() => {
      writes.push(result.current.togglePinnedAgent(agents[2]!, true));
    });
    await act(async () => {});
    expect(pinAgents).toHaveBeenCalledTimes(1);
    expect(result.current.pinnedAgents.map((agent) => agent.id)).toEqual([
      1, 2, 3,
    ]);
    // An earlier failure does not stop the later write.
    await act(async () => {
      first.reject(new Error("failed"));
      await Promise.allSettled(writes);
    });
    expect(jest.mocked(pinAgents).mock.calls).toEqual([[[1, 2]], [[1, 2, 3]]]);
  });

  it("shows the saved pins after every write fails", async () => {
    signedIn("resolved", [1]);
    jest.mocked(pinAgents).mockRejectedValue(new Error("failed"));
    const { result } = renderHook(() => usePinnedAgents());

    await act(async () => {
      await Promise.allSettled([
        result.current.togglePinnedAgent(agents[1]!, true),
        result.current.togglePinnedAgent(agents[2]!, true),
      ]);
    });

    expect(result.current.pinnedAgents.map((agent) => agent.id)).toEqual([1]);
  });

  it("shares one queue across callers", async () => {
    signedIn("resolved", [1, 2]);
    const first = deferred<number[]>();
    jest
      .mocked(pinAgents)
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce([]);
    const { result } = renderHook(() => ({
      sidebar: usePinnedAgents(),
      composer: usePinnedAgents(),
    }));

    const writes: Promise<void>[] = [];
    act(() => {
      writes.push(result.current.sidebar.togglePinnedAgent(agents[1]!, false));
    });
    // Auto-pin on send builds on the sidebar's queued unpin.
    act(() => {
      writes.push(result.current.composer.togglePinnedAgent(agents[2]!, true));
    });
    await act(async () => {
      first.resolve([]);
      await Promise.all(writes);
    });
    expect(jest.mocked(pinAgents).mock.calls).toEqual([[[1]], [[1, 3]]]);
  });

  it("caches the pins the server kept, so a failed refresh shows them", async () => {
    signedIn("resolved", [1]);
    // The server drops agent 1 (disabled elsewhere) and keeps agent 2.
    jest.mocked(pinAgents).mockResolvedValue([2]);
    const { result } = renderHook(() => usePinnedAgents());

    await act(() => result.current.togglePinnedAgent(agents[1]!, true));

    const cacheWrite = mockSwrMutate.mock.calls.find(
      ([key]) => key === "/api/me"
    );
    const update = cacheWrite?.[1] as (user: unknown) => unknown;
    expect(
      update({ id: "user-1", preferences: { pinned_assistants: [1] } })
    ).toEqual({ id: "user-1", preferences: { pinned_assistants: [2] } });
  });

  it("keeps a failed user read, so an ended session still shows its dialog", async () => {
    signedIn("resolved", [1]);
    jest.mocked(pinAgents).mockResolvedValue([1, 2]);
    // The session ended while the pin was saving: /api/me answered 403.
    mockSwrCache.set("/api/me", { error: { status: 403 } });
    const { result } = renderHook(() => usePinnedAgents());

    await act(() => result.current.togglePinnedAgent(agents[1]!, true));

    expect(mockSwrMutate.mock.calls.some(([key]) => key === "/api/me")).toBe(
      false
    );
  });

  it("writes the full list once the user's pins are in", async () => {
    signedIn("resolved", [1]);
    const { result } = renderHook(() => usePinnedAgents());

    expect(result.current.canWritePins).toBe(true);
    await act(() => result.current.togglePinnedAgent(agents[1]!, true));
    expect(pinAgents).toHaveBeenCalledWith([1, 2]);
  });
});

it("limits example agents to preview lists and never saves example pins", async () => {
  signedIn("resolved", []);
  const { result } = renderHook(
    () => ({
      config: useAgents().agents,
      catalog: useAgents({ includeExamples: true }).agents,
      pins: usePinnedAgents(),
    }),
    {
      wrapper: ({ children }) => (
        <SeedContext.Provider value={{ agents: examples }}>
          {children}
        </SeedContext.Provider>
      ),
    }
  );
  expect(result.current.config).toEqual(agents);
  expect(result.current.catalog).toEqual([...examples, ...agents]);
  expect(result.current.pins.canWritePins).toBe(true);
  await act(async () => {
    await result.current.pins.togglePinnedAgent(examples[0]!, true);
  });
  expect(pinAgents).not.toHaveBeenCalled();
});

let mockAgentPath = "/app";
let mockAgentParam = String(examples[1]!.id);
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  useSearchParams: () => new URLSearchParams({ agentId: mockAgentParam }),
  usePathname: () => mockAgentPath,
}));
jest.mock("@/lib/settings/hooks", () => ({ useSettings: () => ({}) }));
jest.mock("@/hooks/useChatSessions", () => () => ({
  currentChatSession: null,
}));

it("resolves a preview URL only in the app chat", () => {
  signedIn("resolved", []);
  const { result, rerender } = renderHook(() => useActiveAgent(), {
    wrapper: ({ children }) => (
      <SeedContext.Provider value={{ agents: examples }}>
        {children}
      </SeedContext.Provider>
    ),
  });
  expect(result.current).toBe(examples[1]);
  mockAgentPath = "/nrf";
  rerender();
  expect(result.current).toBe(agents[0]);
});

let mockIncognito = false;
jest.mock("@/providers/IncognitoProvider", () => ({
  useIncognitoOptional: () => ({ incognitoEnabled: mockIncognito }),
}));

it("hides a bookmarked agent while incognito, and brings it back after", () => {
  signedIn("resolved", []);
  mockAgentPath = "/app";
  const { result, rerender } = renderHook(() => useActiveAgent(), {
    wrapper: ({ children }) => (
      <SeedContext.Provider value={{ agents: examples }}>
        {children}
      </SeedContext.Provider>
    ),
  });
  expect(result.current).toBe(examples[1]);
  mockIncognito = true;
  rerender();
  expect(result.current).toBe(agents[0]);
  mockIncognito = false;
  rerender();
  expect(result.current).toBe(examples[1]);
});

it("offers no chip outside the app's chat pages, so the extension keeps its agent", () => {
  signedIn("resolved", []);
  mockAgentParam = String(agents[1]!.id);
  try {
    mockAgentPath = "/app";
    const { result, rerender } = renderHook(() => useActiveAgent());
    expect(result.current).toBe(agents[1]);
    mockAgentPath = "/nrf";
    rerender();
    expect(result.current).toBe(agents[0]);
  } finally {
    mockAgentParam = String(examples[1]!.id);
    mockAgentPath = "/app";
  }
});

it("starts each visit to a new agent chat from the URL's agent", () => {
  signedIn("resolved", []);
  const [session, a, b] = agents;
  mockAgentParam = String(a!.id);
  try {
    const { result, rerender } = renderHook(() => {
      const chip = useAgentChip();
      useNewChatChipLifetime(chip.key);
      return { key: chip.key, current: useActiveAgent() };
    });
    const visit = (agent: MinimalAgent) => {
      mockAgentParam = String(agent.id);
      rerender();
    };
    expect(result.current.current).toBe(a);

    act(() => setAgentChip(result.current.key, b!.id));
    expect(result.current.current).toBe(b);

    act(() => setAgentChip(result.current.key, null));
    expect(result.current.current).toBe(session);

    visit(b!);
    expect(result.current.current).toBe(b);
    visit(a!);
    expect(result.current.current).toBe(a);
    visit(b!);
    visit(a!);
    expect(result.current.current).toBe(a);
  } finally {
    mockAgentParam = String(examples[1]!.id);
    act(() => setAgentChip(null, null));
  }
});

it("New Session on the same URL drops a new chat's agent pick", () => {
  signedIn("resolved", []);
  const [session, a] = agents;
  mockAgentParam = "";
  try {
    const { result } = renderHook(() => {
      const chip = useAgentChip();
      useNewChatChipLifetime(chip.key);
      return {
        key: chip.key,
        current: useActiveAgent(),
        position: useAppPosition(),
      };
    });
    act(() => setAgentChip(result.current.key, a!.id));
    expect(result.current.current).toBe(a);

    act(() => result.current.position.openNewSession());
    expect(result.current.current).toBe(session);
  } finally {
    mockAgentParam = String(examples[1]!.id);
    act(() => setAgentChip(null, null));
  }
});

it("with no pins, starts a new chat with an agent that is on for the user", () => {
  signedIn("resolved", []);
  mockStates = [
    {
      persona_id: 2,
      installation_policy: "AVAILABLE",
      active: false,
      can_toggle: true,
    },
    {
      persona_id: 3,
      installation_policy: "REQUIRED",
      active: true,
      can_toggle: false,
    },
  ];
  try {
    const { result } = renderHook(() => useSessionAgent());
    expect(result.current).toBe(agents[2]);
  } finally {
    mockStates = [];
  }
});

it("with no pins, waits for the agent states before choosing", () => {
  signedIn("resolved", []);
  mockStatesLoading = true;
  try {
    const { result } = renderHook(() => useSessionAgent());
    expect(result.current).toBeUndefined();
  } finally {
    mockStatesLoading = false;
  }
});
