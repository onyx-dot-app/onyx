import useSWR, { useSWRConfig } from "swr";
import {
  act,
  renderHook,
  setDocumentVisibility,
  waitFor,
} from "@tests/setup/test-utils";
import { prefetchChatFilePreview } from "@/lib/filePreview/hooks";
import { useLibraryFile, useLibraryVersions } from "@/lib/library/hooks";
import {
  FEED_IDLE_AFTER_MS,
  FEED_IDLE_POLL_INTERVAL_MS,
  FEED_POLL_INTERVAL_MS,
  FILE_RECORD_REFRESH_MS,
} from "@/lib/library/live/feed";
import { useLibraryFeed, useLibraryLiveFile } from "@/lib/library/live/hooks";
import {
  feedAnswer,
  feedEntry,
  LIVE_FILE,
  LIVE_FILE_ID,
  mockFetchByPath,
  settingsFallback,
} from "@/lib/library/live/testUtils";
import type { LibraryFileFeedView, LibraryFileView } from "@/lib/library/types";
import { SWR_KEYS } from "@/lib/swr-keys";

jest.mock("@/lib/filePreview/hooks", () => ({
  ...jest.requireActual("@/lib/filePreview/hooks"),
  prefetchChatFilePreview: jest.fn(),
}));

const feedKey = (after: number) => SWR_KEYS.libraryFeed(LIVE_FILE_ID, after);
const FILE_KEY = SWR_KEYS.libraryFile(LIVE_FILE_ID);
const VERSIONS_KEY = SWR_KEYS.libraryVersions(LIVE_FILE_ID);

function fileAt(version: number): LibraryFileView {
  return {
    ...LIVE_FILE,
    newest_version: version,
    file_id: `blob-${version}`,
    size: version * 10,
  };
}

/** True for a call that records a view (Recent). */
function recordsView(path: string): boolean {
  return path === `${FILE_KEY}/view`;
}

function renderFeed(retry = false) {
  return renderHook(() => useLibraryFeed(LIVE_FILE_ID, 3), {
    swrConfig: {
      fallback: settingsFallback(),
      shouldRetryOnError: retry,
    },
  });
}

async function advance(ms: number) {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });
}

function stopAnswer(status: number, code: string) {
  return { status, body: { error_code: code, detail: "no" } };
}

describe("useLibraryFeed", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    setDocumentVisibility(true);
  });

  afterEach(() => {
    jest.useRealTimers();
    setDocumentVisibility(true);
  });

  it("makes no request without a file or a version", async () => {
    const requested = mockFetchByPath(() => undefined);
    renderHook(
      () => [useLibraryFeed(null, 3), useLibraryFeed(LIVE_FILE_ID, null)],
      { swrConfig: { fallback: settingsFallback() } }
    );
    await advance(10 * FEED_POLL_INTERVAL_MS);

    expect(requested).toEqual([]);
  });

  it("polls after the version and gives the entries", async () => {
    let answer = feedAnswer([]);
    const requested = mockFetchByPath(() => ({ body: answer }));
    const { result } = renderFeed();
    await advance(0);
    expect(requested).toEqual([feedKey(3)]);
    expect(result.current.entries).toEqual([]);

    answer = feedAnswer([feedEntry(4), feedEntry(5)], 1);
    await advance(FEED_POLL_INTERVAL_MS);

    expect(requested).toEqual([feedKey(3), feedKey(3)]);
    expect(result.current.newestVersion).toBe(5);
    expect(result.current.entries.map((entry) => entry.version)).toEqual([
      4, 5,
    ]);
    expect(result.current.skipped).toBe(1);
  });

  it("polls every second with SWR's own deduping window", async () => {
    const requested = mockFetchByPath(() => ({ body: feedAnswer([]) }));
    renderHook(() => useLibraryFeed(LIVE_FILE_ID, 3), {
      swrConfig: { fallback: settingsFallback(), dedupingInterval: 2_000 },
    });
    await advance(0);
    await advance(4 * FEED_POLL_INTERVAL_MS);
    expect(requested).toHaveLength(5);
  });

  it("polls less often after two minutes with no version and no input", async () => {
    const requested = mockFetchByPath(() => ({ body: feedAnswer([]) }));
    renderFeed();
    await advance(0);
    await advance(FEED_IDLE_AFTER_MS);
    const busy = requested.length;
    expect(busy).toBeGreaterThanOrEqual(
      FEED_IDLE_AFTER_MS / FEED_POLL_INTERVAL_MS
    );

    await advance(4 * FEED_IDLE_POLL_INTERVAL_MS);
    expect(requested.length - busy).toBeLessThanOrEqual(5);

    // Input makes the page busy again.
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown"));
    });
    await advance(FEED_IDLE_POLL_INTERVAL_MS);
    const afterInput = requested.length;
    await advance(5 * FEED_POLL_INTERVAL_MS);
    expect(requested.length - afterInput).toBe(5);
  });

  it("does not poll while the tab is hidden", async () => {
    const requested = mockFetchByPath(() => ({ body: feedAnswer([]) }));
    renderFeed();
    await advance(0);
    setDocumentVisibility(false);
    await advance(10 * FEED_POLL_INTERVAL_MS);
    expect(requested).toHaveLength(1);

    setDocumentVisibility(true);
    await advance(FEED_POLL_INTERVAL_MS);
    expect(requested).toHaveLength(2);
  });

  it.each([[404, "NOT_FOUND"]])(
    "stops after a %d %s until the window gets focus",
    async (status, code) => {
      let stop = true;
      const requested = mockFetchByPath(() =>
        stop ? stopAnswer(status, code) : { body: feedAnswer([]) }
      );
      renderFeed(true);
      await advance(20 * FEED_POLL_INTERVAL_MS);
      expect(requested).toEqual([feedKey(3)]);

      stop = false;
      act(() => {
        window.dispatchEvent(new Event("focus"));
      });
      await advance(0);
      expect(requested).toHaveLength(2);
      await advance(FEED_POLL_INTERVAL_MS);
      expect(requested).toHaveLength(3);
    }
  );

  it.each([
    [401, "UNAUTHORIZED"],
    [403, "UNAUTHORIZED"],
    [500, "INTERNAL_ERROR"],
  ])(
    "waits longer after each %d %s, then polls again",
    async (status, code) => {
      let failing = true;
      const requested = mockFetchByPath(() =>
        failing
          ? stopAnswer(status, code)
          : { body: feedAnswer([feedEntry(4)]) }
      );
      const { result } = renderFeed(true);
      await advance(0);
      expect(requested).toHaveLength(1);

      // The poll does not run while the feed has an error: only the retries do.
      await advance(3_999);
      expect(requested).toHaveLength(1);
      await advance(1);
      expect(requested).toHaveLength(2);
      await advance(7_999);
      expect(requested).toHaveLength(2);
      await advance(1);
      expect(requested).toHaveLength(3);

      failing = false;
      await advance(16_000);
      expect(requested).toHaveLength(4);
      expect(result.current.entries.map((entry) => entry.version)).toEqual([4]);
      await advance(FEED_POLL_INTERVAL_MS);
      expect(requested).toHaveLength(5);
    }
  );
});

interface ServerOptions {
  /** The feed answer for each `after`; a version with none answers nothing new. */
  feed: Record<number, LibraryFileFeedView | Promise<LibraryFileFeedView>>;
  /** The file record that the server gives now. */
  record: () => LibraryFileView;
}

/** A server for the live file: the feed, the file record and the versions. */
function mockServer({ feed, record }: ServerOptions): string[] {
  const requested: string[] = [];
  jest.spyOn(global, "fetch").mockImplementation(async (input) => {
    const path = String(input);
    requested.push(path);
    let body: unknown;
    if (path === FILE_KEY) body = record();
    else if (path === VERSIONS_KEY) body = [];
    else {
      const after = Number(new URL(path, "http://x").searchParams.get("after"));
      if (!path.includes("/feed") || Number.isNaN(after))
        throw new TypeError(`Unexpected request in test: ${path}`);
      body = (await feed[after]) ?? feedAnswer([], 0, after);
    }
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  return requested;
}

/**
 * The hook as the page uses it: the file comes from the cache of the file
 * key, and the versions list is open. `requested` is the `?version` of the
 * URL.
 */
function renderLive(file: LibraryFileView, initial: number | null) {
  return renderHook(
    ({ requested }) => {
      const { mutate } = useSWRConfig();
      const cached = useSWR<LibraryFileView>(FILE_KEY, null).data;
      const current = cached ?? file;
      useLibraryVersions(current.id);
      return {
        live: useLibraryLiveFile(current, requested),
        current,
        mutate,
      };
    },
    {
      initialProps: { requested: initial },
      swrConfig: { fallback: settingsFallback() },
    }
  );
}

describe("useLibraryLiveFile", () => {
  it("reads the file record with no view when versions arrive", async () => {
    const fresh: LibraryFileView = {
      ...fileAt(5),
      name: "Plan.txt",
      mime_type: "text/plain",
    };
    const requested = mockServer({
      feed: { 3: feedAnswer([feedEntry(4), feedEntry(5)], 2) },
      record: () => fresh,
    });
    const { result } = renderLive(LIVE_FILE, null);

    await waitFor(() => expect(result.current.live.event).not.toBeNull());
    expect(result.current.live.event).toMatchObject({
      fileId: LIVE_FILE_ID,
      arrived: 4,
      seenFrom: 3,
      entry: { version: 5 },
    });
    // The name and the type come from the server.
    await waitFor(() => expect(result.current.current).toEqual(fresh));
    await waitFor(() => expect(requested).toContain(feedKey(5)));
    expect(requested.filter((path) => path === VERSIONS_KEY)).toHaveLength(2);
    expect(requested.filter(recordsView)).toEqual([]);
  });

  it("keeps the event when the file record sees the new version first", async () => {
    let releaseFeed: (answer: LibraryFileFeedView) => void = () => {};
    const slowFeed = new Promise<LibraryFileFeedView>((resolve) => {
      releaseFeed = resolve;
    });
    const requested = mockServer({
      feed: { 3: slowFeed },
      record: () => fileAt(4),
    });
    const { result } = renderLive(LIVE_FILE, null);
    await waitFor(() => expect(requested).toContain(feedKey(3)));

    // A focus revalidation of the file route, or the person's own upload.
    await act(async () => {
      await result.current.mutate(FILE_KEY, fileAt(4), { revalidate: false });
    });
    expect(result.current.current.newest_version).toBe(4);
    await act(async () => {
      releaseFeed(feedAnswer([feedEntry(4)]));
    });

    await waitFor(() =>
      expect(result.current.live.event?.entry.version).toBe(4)
    );
    expect(result.current.live.event?.seenFrom).toBe(3);
    await waitFor(() => expect(requested).toContain(feedKey(4)));
  });

  it("gives a second event for the next version", async () => {
    let newest = 4;
    let releaseSecond: () => void = () => {};
    const second = new Promise<LibraryFileFeedView>((resolve) => {
      releaseSecond = () => resolve(feedAnswer([feedEntry(5)]));
    });
    mockServer({
      feed: { 3: feedAnswer([feedEntry(4)]), 4: second },
      record: () => fileAt(newest),
    });
    const { result } = renderLive(LIVE_FILE, null);
    await waitFor(() =>
      expect(result.current.live.event?.entry.version).toBe(4)
    );

    act(() => result.current.live.dismiss());
    expect(result.current.live.event).toBeNull();
    newest = 5;
    await act(async () => releaseSecond());

    await waitFor(() =>
      expect(result.current.live.event).toMatchObject({
        entry: { version: 5 },
        seenFrom: 4,
        arrived: 1,
      })
    );
    await waitFor(() => expect(result.current.current.newest_version).toBe(5));
  });

  it("makes no feed request for an older version", async () => {
    const paths = mockServer({ feed: {}, record: () => LIVE_FILE });
    const { result } = renderLive(LIVE_FILE, 2);
    await act(async () => {});

    expect(paths.filter((path) => path.includes("/feed"))).toEqual([]);
    expect(result.current.live).toMatchObject({ event: null });
  });

  it("stops the feed when the version of the URL became older", async () => {
    const requested = mockServer({
      feed: { 3: feedAnswer([feedEntry(4)]) },
      record: () => fileAt(4),
    });
    // `?version=3` names the newest version, so the page follows it.
    const { result } = renderLive(LIVE_FILE, 3);
    await waitFor(() =>
      expect(result.current.live.event?.entry.version).toBe(4)
    );
    await waitFor(() => expect(result.current.current.newest_version).toBe(4));

    expect(requested).not.toContain(feedKey(4));
  });

  it("gives no event to a person who opens the earlier version later", async () => {
    mockServer({
      feed: { 3: feedAnswer([feedEntry(4)]) },
      record: () => fileAt(4),
    });
    const { result, rerender } = renderLive(LIVE_FILE, null);
    await waitFor(() =>
      expect(result.current.live.event?.entry.version).toBe(4)
    );

    rerender({ requested: 3 });
    expect(result.current.live.event).toBeNull();
    rerender({ requested: 4 });
    expect(result.current.live.event?.entry.version).toBe(4);
  });

  it("reads the file record when the newest version went away", async () => {
    const requested = mockServer({
      feed: { 3: { newest_version: 2, skipped: 0, entries: [] } },
      record: () => fileAt(2),
    });
    const { result } = renderLive(LIVE_FILE, null);

    await waitFor(() => expect(result.current.current.newest_version).toBe(2));
    expect(result.current.live.event).toBeNull();
    // One read for the version that went away, not one for each poll.
    expect(requested.filter((path) => path === FILE_KEY)).toEqual([FILE_KEY]);
    expect(requested.filter(recordsView)).toEqual([]);
  });
});

/**
 * The hook as the page uses it, with the page's own read of the file
 * record, so a revalidation of the record key makes a request.
 */
function renderFollowed() {
  return renderHook(
    () => {
      const record = useLibraryFile(LIVE_FILE_ID);
      return { record, live: useLibraryLiveFile(record.data, null) };
    },
    { swrConfig: { fallback: settingsFallback() } }
  );
}

describe("useLibraryLiveFile and the file record", () => {
  beforeEach(() => {
    jest.mocked(prefetchChatFilePreview).mockClear();
  });

  it("starts the load of the new version's content before the record read ends", async () => {
    let records = 0;
    const requested = mockFetchByPath((path) => {
      if (path === FILE_KEY) {
        records += 1;
        // The second read, after the event, does not answer.
        return records === 1 ? { body: LIVE_FILE } : { body: null, hang: true };
      }
      if (path === VERSIONS_KEY) return { body: [] };
      if (path === feedKey(3)) return { body: feedAnswer([feedEntry(4)]) };
      if (path === feedKey(4)) return { body: feedAnswer([], 0, 4) };
      return undefined;
    });
    const { result } = renderFollowed();

    await waitFor(() =>
      expect(result.current.live.event?.entry.version).toBe(4)
    );
    expect(prefetchChatFilePreview).toHaveBeenCalledWith("blob-4", "Plan.md");
    expect(requested.filter((path) => path === FILE_KEY)).toHaveLength(2);
    // The record still names v3: the load did not wait for it.
    expect(result.current.record.data?.file_id).toBe("blob-3");
  });

  it.each([[404, "NOT_FOUND"]])(
    "reads the record again after a %d %s from the feed",
    async (status, code) => {
      let gone = false;
      const requested = mockFetchByPath((path) => {
        if (path === FILE_KEY)
          return gone ? stopAnswer(status, code) : { body: LIVE_FILE };
        if (path === feedKey(3)) {
          gone = true;
          return stopAnswer(status, code);
        }
        return undefined;
      });
      const { result } = renderFollowed();

      await waitFor(() =>
        expect(result.current.record.error).toMatchObject({ status })
      );
      expect(requested).toEqual([FILE_KEY, feedKey(3), FILE_KEY]);
    }
  );

  it("reads the next file's record after a read of the file before it", async () => {
    const other: LibraryFileView = { ...LIVE_FILE, id: "other-file" };
    const otherKey = SWR_KEYS.libraryFile(other.id);
    const requested: string[] = [];
    let answerFirst = () => {};
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    jest.spyOn(global, "fetch").mockImplementation(async (input) => {
      const path = String(input);
      requested.push(path);
      if (path === FILE_KEY)
        return new Promise<Response>((resolve) => {
          answerFirst = () => resolve(json(fileAt(4)));
        });
      if (path === otherKey) return json({ ...other, newest_version: 4 });
      if (path.endsWith("after=3")) return json(feedAnswer([feedEntry(4)]));
      return json(feedAnswer([], 0, 4));
    });
    const { result, rerender } = renderHook(
      ({ file }) => useLibraryLiveFile(file, null),
      {
        initialProps: { file: LIVE_FILE },
        swrConfig: { fallback: settingsFallback() },
      }
    );
    await waitFor(() => expect(requested).toContain(FILE_KEY));

    rerender({ file: other });
    await waitFor(() => expect(result.current.event?.fileId).toBe(other.id));
    expect(requested).not.toContain(otherKey);
    act(() => answerFirst());
    await waitFor(() => expect(requested).toContain(otherKey));
  });

  describe("while it follows", () => {
    beforeEach(() => {
      jest.useFakeTimers();
      setDocumentVisibility(true);
    });

    afterEach(() => {
      jest.useRealTimers();
      setDocumentVisibility(true);
    });

    it("picks up a rename, which makes no version", async () => {
      let record = LIVE_FILE;
      const requested = mockFetchByPath((path) => {
        if (path === FILE_KEY) return { body: record };
        if (path === feedKey(3)) return { body: feedAnswer([]) };
        return undefined;
      });
      const { result } = renderFollowed();
      await advance(0);
      expect(result.current.record.data?.name).toBe("Plan.md");

      record = { ...LIVE_FILE, name: "Launch plan.md" };
      await advance(FILE_RECORD_REFRESH_MS);
      expect(result.current.record.data?.name).toBe("Launch plan.md");
      expect(requested.filter(recordsView)).toEqual([]);
    });

    it("stops the feed and the record reads when the file is deleted", async () => {
      let deleted = false;
      const gone = { body: { detail: "Not found" }, status: 404 };
      const requested = mockFetchByPath((path) => {
        if (path === FILE_KEY) return deleted ? gone : { body: LIVE_FILE };
        if (path === feedKey(3))
          return deleted ? gone : { body: feedAnswer([]) };
        return undefined;
      });
      renderFollowed();
      await advance(0);

      deleted = true;
      await advance(FILE_RECORD_REFRESH_MS);
      await advance(FEED_POLL_INTERVAL_MS);
      const requests = requested.length;
      await advance(3 * FILE_RECORD_REFRESH_MS);
      expect(requested).toHaveLength(requests);
    });

    /** The file route: each read waits until the test answers it. */
    function mockHeldRecord() {
      const reads: ((record: LibraryFileView) => Promise<void>)[] = [];
      const json = (body: unknown) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      jest.spyOn(global, "fetch").mockImplementation(async (input) => {
        const path = String(input);
        if (path === feedKey(3)) return json(feedAnswer([]));
        if (path !== FILE_KEY)
          throw new TypeError(`Unexpected request in test: ${path}`);
        return new Promise<Response>((resolve) => {
          reads.push((record) =>
            act(async () => {
              resolve(json(record));
              await jest.advanceTimersByTimeAsync(0);
            })
          );
        });
      });
      return reads;
    }

    it("writes the answer of a read that takes longer than the interval", async () => {
      const reads = mockHeldRecord();
      const { result } = renderFollowed();
      await advance(0);
      await reads[0]!(LIVE_FILE);

      await advance(FILE_RECORD_REFRESH_MS);
      await advance(2 * FILE_RECORD_REFRESH_MS);
      expect(reads).toHaveLength(2);
      await reads[1]!({ ...LIVE_FILE, name: "New name.md" });
      expect(result.current.record.data?.name).toBe("New name.md");
      await advance(FILE_RECORD_REFRESH_MS);
      expect(reads).toHaveLength(3);
    });

    it("does not replace a newer answer of the page's own read", async () => {
      const reads = mockHeldRecord();
      const { result } = renderFollowed();
      await advance(0);
      await reads[0]!(LIVE_FILE);

      await advance(FILE_RECORD_REFRESH_MS);
      // A rename reads the record through SWR while the timer's read waits.
      act(() => void result.current.record.refresh());
      await advance(0);
      const renamed = { ...LIVE_FILE, name: "New name.md" };
      await reads[2]!(renamed);
      await reads[1]!({ ...LIVE_FILE, name: "Old name.md" });
      expect(result.current.record.data?.name).toBe("New name.md");
      // It reads once more, as its answer can also be the newer one.
      await reads[3]!(renamed);
      expect(reads).toHaveLength(4);
    });

    it("keeps the record on a server error", async () => {
      let failing = false;
      mockFetchByPath((path) => {
        if (path === FILE_KEY)
          return failing
            ? stopAnswer(500, "INTERNAL_ERROR")
            : { body: LIVE_FILE };
        if (path === feedKey(3)) return { body: feedAnswer([]) };
        return undefined;
      });
      const { result } = renderFollowed();
      await advance(0);

      failing = true;
      await advance(FILE_RECORD_REFRESH_MS);
      expect(result.current.record.error).toBeUndefined();
      expect(result.current.record.data).toEqual(LIVE_FILE);
    });
  });
});
