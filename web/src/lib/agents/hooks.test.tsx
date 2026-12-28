import { act, deferred, renderHook } from "@tests/setup/test-utils";
import { SeedContext } from "@/lib/dev/hooks";
import { agents as examples } from "@/lib/dev/catalogExamples";
import {
  useActiveAgent,
  useAgentFileIds,
  useAgents,
  usePinnedAgents,
} from "@/lib/agents/hooks";
import { useProjectsContext } from "@/lib/projects/providers";
import type { ProjectFile } from "@/lib/projects/types";
import { pinAgents } from "@/lib/agents/svc";
import { useUser } from "@/providers/UserProvider";
import type { UserResolution } from "@/providers/UserProvider";
import type { MinimalAgent } from "@/lib/agents/types";

const agents = [
  { id: 1, name: "One" },
  { id: 2, name: "Two" },
  { id: 3, name: "Three" },
] as unknown as MinimalAgent[];

jest.mock("swr", () => ({
  ...jest.requireActual<typeof import("swr")>("swr"),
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

beforeEach(() => jest.mocked(pinAgents).mockReset());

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

  it("does not roll a failed write back over a later one", async () => {
    signedIn("resolved", [1]);
    const first = deferred<void>();
    jest
      .mocked(pinAgents)
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce(undefined);
    const { result } = renderHook(() => usePinnedAgents());

    let firstWrite: Promise<void> = Promise.resolve();
    act(() => {
      firstWrite = result.current.togglePinnedAgent(agents[1]!, true);
    });
    await act(() => result.current.togglePinnedAgent(agents[2]!, true));
    await act(async () => {
      first.reject(new Error("failed"));
      await expect(firstWrite).rejects.toThrow("failed");
    });

    expect(result.current.pinnedAgents.map((agent) => agent.id)).toEqual([
      1, 2, 3,
    ]);
  });

  it("puts back the saved pins when overlapping writes both fail", async () => {
    signedIn("resolved", [1]);
    const first = deferred<void>();
    const second = deferred<void>();
    jest
      .mocked(pinAgents)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const { result } = renderHook(() => usePinnedAgents());

    const writes: Promise<void>[] = [];
    act(() => {
      writes.push(result.current.togglePinnedAgent(agents[1]!, true));
    });
    act(() => {
      writes.push(result.current.togglePinnedAgent(agents[2]!, true));
    });
    await act(async () => {
      first.reject(new Error("failed"));
      second.reject(new Error("failed"));
      const settled = await Promise.allSettled(writes);
      expect(settled.map((write) => write.status)).toEqual([
        "rejected",
        "rejected",
      ]);
    });

    expect(result.current.pinnedAgents.map((agent) => agent.id)).toEqual([1]);
  });

  it("keeps a saved write when a later one fails", async () => {
    signedIn("resolved", [1]);
    jest
      .mocked(pinAgents)
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error("failed"));
    const { result } = renderHook(() => usePinnedAgents());

    await act(() => result.current.togglePinnedAgent(agents[1]!, true));
    await act(async () => {
      await expect(
        result.current.togglePinnedAgent(agents[2]!, true)
      ).rejects.toThrow("failed");
    });

    expect(result.current.pinnedAgents.map((agent) => agent.id)).toEqual([
      1, 2,
    ]);
  });

  it("keeps an earlier write that succeeds after a later one fails", async () => {
    signedIn("resolved", [1]);
    const first = deferred<void>();
    jest
      .mocked(pinAgents)
      .mockReturnValueOnce(first.promise)
      .mockRejectedValueOnce(new Error("failed"));
    const { result } = renderHook(() => usePinnedAgents());

    let firstWrite: Promise<void> = Promise.resolve();
    act(() => {
      firstWrite = result.current.togglePinnedAgent(agents[1]!, true);
    });
    await act(async () => {
      await expect(
        result.current.togglePinnedAgent(agents[2]!, true)
      ).rejects.toThrow("failed");
    });
    await act(async () => {
      first.resolve();
      await firstWrite;
    });

    expect(result.current.pinnedAgents.map((agent) => agent.id)).toEqual([
      1, 2,
    ]);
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
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  useSearchParams: () =>
    new URLSearchParams({ agentId: String(examples[1]!.id) }),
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

  it("keeps a file whose upload ends before the form renders again", async () => {
    const { hook, setFileIds, formIds, succeed } = startUpload();

    await hook.uploadFiles(files, setFileIds);
    expect(formIds()).toEqual(["temp_1"]);
    succeed();

    expect(formIds()).toEqual(["final-1"]);
  });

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
