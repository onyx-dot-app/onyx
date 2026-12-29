import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import {
  filterLibraryPickerEntries,
  useLibraryChildren,
  useLibraryDrives,
  useLibrarySearch,
  useNewSessionLibraryFile,
} from "@/lib/library/hooks";
import { LIVE_FILE } from "@/lib/library/live/testUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { LibraryChild } from "@/lib/library/types";

const ROOT = { id: "root-1", name: "My files" };

/** A server whose GET of the drives gives `listed`; a POST makes My files. */
function mockDrives(listed: unknown[]): string[] {
  const calls: string[] = [];
  jest.spyOn(global, "fetch").mockImplementation(async (input, init) => {
    const call = `${init?.method ?? "GET"} ${String(input)}`;
    calls.push(call);
    if (String(input) !== SWR_KEYS.libraryDrives)
      throw new TypeError(`Unexpected request in test: ${call}`);
    const body = init?.method === "POST" ? [ROOT] : listed;
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  return calls;
}

afterEach(() => {
  jest.restoreAllMocks();
});

/**
 * A server whose search answers each request once `release(url)` runs, with
 * one row named after the request's term and page.
 */
function mockSearchServer() {
  const pending = new Map<string, () => void>();
  jest.spyOn(global, "fetch").mockImplementation(async (input) => {
    const url = new URL(String(input), "http://localhost");
    const name = `${url.searchParams.get("q")}-${url.searchParams.get("page")}`;
    await new Promise<void>((resolve) => pending.set(name, resolve));
    return new Response(
      JSON.stringify({ items: [{ id: name, name }], total_items: 1 }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  });
  return (name: string) =>
    act(async () => {
      await waitFor(() => expect(pending.has(name)).toBe(true));
      pending.get(name)?.();
    });
}

describe("useLibrarySearch", () => {
  function names(data: { items: { name: string }[] } | undefined) {
    return data?.items.map((item) => item.name);
  }

  it("keeps a term's rows for its next page, not for a new term", async () => {
    const release = mockSearchServer();
    const { result, rerender } = renderHook(
      ({ q, page }) => useLibrarySearch(q, { page, pageSize: 10 }),
      { initialProps: { q: "plan", page: 0 } }
    );
    await release("plan-0");
    await waitFor(() => expect(names(result.current.data)).toEqual(["plan-0"]));

    rerender({ q: "plan", page: 1 });
    expect(names(result.current.data)).toEqual(["plan-0"]);
    await release("plan-1");
    await waitFor(() => expect(names(result.current.data)).toEqual(["plan-1"]));

    rerender({ q: "budget", page: 0 });
    expect(result.current.data).toBeUndefined();
    expect(result.current.isLoading).toBe(true);
    await release("budget-0");
    await waitFor(() =>
      expect(names(result.current.data)).toEqual(["budget-0"])
    );
  });
});

describe("useLibraryChildren", () => {
  it("shows the failure of a page, not the rows of the page before", async () => {
    jest.spyOn(global, "fetch").mockImplementation(async (input) => {
      const { searchParams } = new URL(String(input), "http://localhost");
      const first = searchParams.get("page") === "0";
      return new Response(
        JSON.stringify(
          first ? { items: [{ id: "a", name: "a" }], total_items: 60 } : {}
        ),
        {
          status: first ? 200 : 500,
          headers: { "Content-Type": "application/json" },
        }
      );
    });
    const { result, rerender } = renderHook(
      ({ page }) =>
        useLibraryChildren("folder", {
          page,
          pageSize: 50,
          sort: "name",
          order: "asc",
        }),
      { initialProps: { page: 0 } }
    );
    await waitFor(() => expect(result.current.data?.total_items).toBe(60));

    rerender({ page: 1 });
    expect(result.current.data?.total_items).toBe(60);
    await waitFor(() => expect(result.current.error).toBeDefined());
    expect(result.current.data).toBeUndefined();
  });
});

describe("useLibraryDrives", () => {
  it("makes My files when the user has none yet", async () => {
    const calls = mockDrives([]);
    const { result } = renderHook(() => useLibraryDrives());

    await waitFor(() => expect(result.current.root?.id).toBe("root-1"));
    expect(calls).toEqual([
      `GET ${SWR_KEYS.libraryDrives}`,
      `POST ${SWR_KEYS.libraryDrives}`,
    ]);
  });

  it("only reads when My files exists", async () => {
    const calls = mockDrives([ROOT]);
    const { result } = renderHook(() => useLibraryDrives());

    await waitFor(() => expect(result.current.root?.id).toBe("root-1"));
    expect(calls).toEqual([`GET ${SWR_KEYS.libraryDrives}`]);
  });
});

describe("useNewSessionLibraryFile", () => {
  const FILE: ChatArtifactFile = {
    file_id: "blob-1",
    name: "report.md",
    title: null,
    path: "/outputs/report.md",
    display_path: "report.md",
    size: 1,
    mime_type: "text/markdown",
    artifact_id: LIVE_FILE.id,
    version: 1,
    thumbnail_file_id: null,
    chat_id: "chat",
    access: "owner",
    library: LIVE_FILE,
  };

  it("opens the file and attaches its Library file by its Library name", () => {
    const openPanelFile = jest.fn();
    const { result } = renderHook(() =>
      useNewSessionLibraryFile(true, true, openPanelFile)
    );

    act(() => result.current.openFile(FILE, false));

    expect(openPanelFile).toHaveBeenCalledWith(FILE, false);
    expect(result.current.mention).toEqual({
      type: "library_file",
      artifact_id: LIVE_FILE.id,
      name: LIVE_FILE.name,
    });
  });

  it("attaches nothing for a file that is not in the Library", () => {
    const openPanelFile = jest.fn();
    const { result } = renderHook(() =>
      useNewSessionLibraryFile(true, true, openPanelFile)
    );

    act(() => result.current.openFile({ ...FILE, library: null }, false));

    expect(openPanelFile).toHaveBeenCalled();
    expect(result.current.mention).toBeNull();
  });

  it("keeps the composer the link's when its file fails to load", () => {
    const { result } = renderHook(() =>
      useNewSessionLibraryFile(true, true, jest.fn())
    );
    expect(result.current.linkDone).toBe(false);

    act(() => result.current.onFailed());

    expect(result.current.linkDone).toBe(true);
    expect(result.current.mention).toBeNull();
  });

  it("drops the mention when the page leaves the new session", () => {
    const { result, rerender } = renderHook(
      ({ onNewSession }) =>
        useNewSessionLibraryFile(onNewSession, onNewSession, jest.fn()),
      { initialProps: { onNewSession: true } }
    );
    act(() => result.current.openFile(FILE, false));
    expect(result.current.mention).not.toBeNull();

    rerender({ onNewSession: false });

    expect(result.current.mention).toBeNull();
  });
});

describe("filterLibraryPickerEntries", () => {
  function names(query: string, ...found: string[]): string[] {
    const library = found.map((name, index) => ({
      kind: "library" as const,
      item: { kind: "file", id: `f-${index}`, name } as LibraryChild,
    }));
    return (
      filterLibraryPickerEntries(
        { skills: [], integrations: [], library },
        query
      ).library ?? []
    ).map((entry) => entry.item.name);
  }

  test("splits the query and drops stopwords as the server's search does", () => {
    expect(names("budget,2026", "budget-2026.md")).toEqual(["budget-2026.md"]);
    expect(names("the plan for 2026", "plan 2026.md")).toEqual([
      "plan 2026.md",
    ]);
    expect(names("what's new", "new hires.md")).toEqual(["new hires.md"]);
    expect(names("a\u0300 plan", "plan.md")).toEqual(["plan.md"]);
  });

  test("keeps the stopwords of a query that has only stopwords", () => {
    expect(names("the", "the end.md", "plan.md")).toEqual(["the end.md"]);
  });

  test("ranks a name with a word that starts with the first term after a name that starts with the query", () => {
    expect(names("plan", "my plan.md", "airplane.md", "plans.md")).toEqual([
      "plans.md",
      "my plan.md",
      "airplane.md",
    ]);
  });
});
