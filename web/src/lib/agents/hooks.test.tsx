import { act, deferred, renderHook } from "@tests/setup/test-utils";
import { SeedContext } from "@/lib/dev/hooks";
import { toast } from "@opal/layouts";
import { agents as examples } from "@/lib/dev/catalogExamples";
import {
  useActiveAgent,
  useAgentFileIds,
  useAgents,
  usePinnedAgents,
} from "@/lib/agents/hooks";
import { useProjectsContext } from "@/lib/projects/providers";
import type { ProjectFile } from "@/lib/projects/types";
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
        : key === "/api/user/projects"
          ? []
          : agents,
    error: undefined,
    isLoading: key === "/api/persona/states" && mockStatesLoading,
    mutate: jest.fn(),
  }),
  useSWRConfig: () => ({ mutate: mockSwrMutate, cache: mockSwrCache }),
}));
jest.mock("@/providers/UserProvider", () => ({ useUser: jest.fn() }));
jest.mock("@/lib/agents/svc", () => ({ pinAgents: jest.fn() }));
jest.mock("@/lib/projects/providers", () => ({
  useProjectsContext: jest.fn(),
}));

type BeginUpload = ReturnType<typeof useProjectsContext>["beginUpload"];

function projectFile(id: string, tempId = id): ProjectFile {
  return { id, temp_id: tempId } as ProjectFile;
}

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
  it("drops a disabled agent's pin from the cached user", async () => {
    signedIn("resolved", [1, 2]);
    const { result } = renderHook(() => usePinnedAgents());
    await act(() => result.current.dropCachedPin(1));

    const [key, update, options] = mockSwrMutate.mock.calls[0]!;
    expect(key).toBe("/api/me");
    expect(options).toEqual({ revalidate: false });
    expect(
      update({ id: "user-1", preferences: { pinned_assistants: [1, 2] } })
    ).toEqual({ id: "user-1", preferences: { pinned_assistants: [2] } });
  });

  it("leaves a failed read of the user alone", async () => {
    signedIn("resolved", [1, 2]);
    mockSwrCache.set("/api/me", { error: new Error("ended") });
    const { result } = renderHook(() => usePinnedAgents());
    await act(() => result.current.dropCachedPin(1));
    expect(mockSwrMutate).not.toHaveBeenCalled();
  });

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

  it("drops a write queued under another account after a switch", async () => {
    signedIn("resolved", [1]);
    const first = deferred<number[]>();
    jest.mocked(pinAgents).mockReturnValueOnce(first.promise);
    const { result, rerender } = renderHook(() => usePinnedAgents());

    const writes: Promise<void>[] = [];
    act(() => {
      writes.push(result.current.togglePinnedAgent(agents[1]!, true));
    });
    act(() => {
      writes.push(result.current.togglePinnedAgent(agents[2]!, true));
    });
    await act(async () => {});
    // Sign out and in as another account while the first write runs.
    jest.mocked(useUser).mockReturnValue({
      user: { id: "user-2", preferences: { pinned_assistants: [] } },
      userResolution: "resolved",
      refreshUser: jest.fn(),
    } as unknown as ReturnType<typeof useUser>);
    rerender();
    await act(async () => {
      first.resolve([1, 2]);
      await Promise.allSettled(writes);
    });

    expect(pinAgents).toHaveBeenCalledTimes(1);
    expect(result.current.pinnedAgents).toEqual([]);
  });

  it("leaves the new account's cached user alone after a write that ran through a switch", async () => {
    signedIn("resolved", [1]);
    const first = deferred<number[]>();
    jest.mocked(pinAgents).mockReturnValueOnce(first.promise);
    const { result, rerender } = renderHook(() => usePinnedAgents());

    let write: Promise<void> = Promise.resolve();
    act(() => {
      write = result.current.togglePinnedAgent(agents[1]!, true);
    });
    await act(async () => {});
    expect(pinAgents).toHaveBeenCalledTimes(1);
    // The write is on the wire when the user signs in as another account.
    const refreshSecondUser = jest.fn();
    jest.mocked(useUser).mockReturnValue({
      user: { id: "user-2", preferences: { pinned_assistants: [] } },
      userResolution: "resolved",
      refreshUser: refreshSecondUser,
    } as unknown as ReturnType<typeof useUser>);
    rerender();
    await act(async () => {
      first.resolve([1, 2]);
      await write;
    });

    expect(mockSwrMutate.mock.calls.some(([key]) => key === "/api/me")).toBe(
      false
    );
    expect(refreshSecondUser).not.toHaveBeenCalled();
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
    // A pin from another caller builds on the sidebar's queued unpin.
    act(() => {
      writes.push(result.current.composer.togglePinnedAgent(agents[2]!, true));
    });
    await act(async () => {
      first.resolve([]);
      await Promise.all(writes);
    });
    expect(jest.mocked(pinAgents).mock.calls).toEqual([[[1]], [[1, 3]]]);
  });

  it.each([
    ["a pin", [1, 2], 2, true, [1, 2, 3], [3, 1, 2]],
    ["an unpin", [1, 2, 3], 1, false, [1, 3], [3, 1]],
  ])(
    "a reorder while another caller's %s writes keeps it, and waits for it",
    async (_, saved, index, shouldPin, afterToggle, reordered) => {
      signedIn("resolved", saved);
      const first = deferred<number[]>();
      jest
        .mocked(pinAgents)
        .mockReturnValueOnce(first.promise)
        .mockResolvedValueOnce([]);
      const { result } = renderHook(() => ({
        sidebar: usePinnedAgents(),
        customize: usePinnedAgents(),
      }));

      const writes: Promise<void>[] = [];
      act(() => {
        writes.push(
          result.current.customize.togglePinnedAgent(agents[index]!, shouldPin)
        );
      });
      // The sidebar drags the last row to the top of the rows it shows now.
      const shown = result.current.sidebar.pinnedAgents;
      expect(shown.map((agent) => agent.id)).toEqual(afterToggle);
      act(() => {
        writes.push(
          result.current.sidebar.updatePinnedAgents([
            shown.at(-1)!,
            ...shown.slice(0, -1),
          ])
        );
      });
      await act(async () => {});
      expect(pinAgents).toHaveBeenCalledTimes(1);

      await act(async () => {
        first.resolve(afterToggle);
        await Promise.all(writes);
      });
      expect(jest.mocked(pinAgents).mock.calls).toEqual([
        [afterToggle],
        [reordered],
      ]);
    }
  );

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
let mockChatParam = "";
let mockPageShown = true;
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  useSearchParams: () =>
    new URLSearchParams({
      agentId: mockAgentParam,
      ...(mockChatParam ? { chatId: mockChatParam } : {}),
    }),
  usePathname: () => mockAgentPath,
  useKeptPageShown: () => mockPageShown,
}));
jest.mock("@/lib/settings/hooks", () => ({ useSettings: () => ({}) }));
let mockIncognito = false;
jest.mock("@/providers/IncognitoProvider", () => ({
  useIncognitoOptional: () => ({ incognitoEnabled: mockIncognito }),
}));

afterEach(() => {
  mockAgentPath = "/app";
  mockAgentParam = String(examples[1]!.id);
  mockChatParam = "";
  mockPageShown = true;
  mockStates = [];
  mockStatesLoading = false;
  mockIncognito = false;
});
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

describe("useAgentFileIds", () => {
  const files = [new File(["text"], "notes.txt")];

  function startUpload() {
    let onSuccess: Parameters<BeginUpload>[2];
    let onFailure: Parameters<BeginUpload>[3];
    const beginUpload: BeginUpload = async (
      _files,
      _project,
      success,
      failure
    ) => {
      onSuccess = success;
      onFailure = failure;
      return [projectFile("temp_1")];
    };
    jest
      .mocked(useProjectsContext)
      .mockReturnValue({ beginUpload } as ReturnType<
        typeof useProjectsContext
      >);
    // The form's values. No test renders again after a change, so the hook
    // never gets them back through syncFileIds.
    let formIds: string[] = [];
    const setFileIds = (ids: string[]) => {
      formIds = ids;
    };
    const { result } = renderHook(() => useAgentFileIds());
    return {
      hook: result.current,
      setFileIds,
      formIds: () => formIds,
      succeed: () =>
        onSuccess?.({
          user_files: [projectFile("final-1", "temp_1")],
          rejected_files: [],
        }),
      fail: () => onFailure?.(["temp_1"]),
    };
  }

  it("keeps a file that the user picked while the upload ran", async () => {
    const { hook, setFileIds, formIds, succeed } = startUpload();

    await hook.uploadFiles(files, setFileIds);
    hook.changeFileIds((ids) => [...ids, "picked"], setFileIds);
    succeed();

    expect(formIds()).toEqual(["final-1", "picked"]);
  });

  it("drops only the file whose upload failed", async () => {
    const { hook, setFileIds, formIds, fail } = startUpload();

    hook.syncFileIds(["saved"]);
    await hook.uploadFiles(files, setFileIds);
    fail();

    expect(formIds()).toEqual(["saved"]);
  });
});
