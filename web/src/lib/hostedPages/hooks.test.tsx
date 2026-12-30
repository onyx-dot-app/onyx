import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import { useSWRConfig } from "swr";
import messages from "@/i18n/messages/en.json";
import {
  PAGE_REQUEST_STOP_CAUSES,
  type PageRequestOutcome,
} from "@/lib/hostedPages/requests";
import {
  useIsHostedPage,
  usePageData,
  useRecordHostedPageOpen,
  useRefreshHostedPages,
  useSetChatArtifactHosted,
} from "@/lib/hostedPages/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

describe("useRefreshHostedPages", () => {
  afterEach(() => jest.restoreAllMocks());

  test("reads a file's state again when the agent hosts it", async () => {
    const fetchMock = jest.spyOn(global, "fetch");
    fetchMock.mockResolvedValueOnce(json({ hosted: false }));
    const { result, rerender } = renderHook(
      ({ hosted }: { hosted: string[] }) => {
        useRefreshHostedPages(hosted);
        return useIsHostedPage(ARTIFACT_ID);
      },
      { initialProps: { hosted: [] as string[] } }
    );
    await waitFor(() => expect(result.current).toBe(false));

    fetchMock.mockResolvedValueOnce(json({ hosted: true }));
    rerender({ hosted: [ARTIFACT_ID] });
    await waitFor(() => expect(result.current).toBe(true));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

describe("useRecordHostedPageOpen", () => {
  afterEach(() => jest.restoreAllMocks());

  test("reports one open when a page starts to run", () => {
    const fetchMock = jest.spyOn(global, "fetch");
    fetchMock.mockImplementation(async () => json(null));
    const { rerender } = renderHook(
      ({ artifactId }: { artifactId: string | null }) =>
        useRecordHostedPageOpen(artifactId),
      { initialProps: { artifactId: null as string | null } }
    );
    expect(fetchMock).not.toHaveBeenCalled();

    rerender({ artifactId: ARTIFACT_ID });
    rerender({ artifactId: ARTIFACT_ID });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      `${SWR_KEYS.hostedPage(ARTIFACT_ID)}/open`,
      { method: "POST" }
    );
  });

  test("a failed report does not break the page", async () => {
    const fetchMock = jest.spyOn(global, "fetch");
    fetchMock.mockRejectedValue(new Error("offline"));
    renderHook(() => useRecordHostedPageOpen(ARTIFACT_ID));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  });
});

describe("useIsHostedPage", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => jest.restoreAllMocks());

  function renderState(artifactId: string | null) {
    return renderHook(() => ({
      hosted: useIsHostedPage(artifactId),
      mutate: useSWRConfig().mutate,
    }));
  }

  test("is not known until the first read ends", async () => {
    fetchMock.mockResolvedValueOnce(json({ hosted: true }));
    const { result } = renderState(ARTIFACT_ID);
    expect(result.current.hosted).toBeNull();
    await waitFor(() => expect(result.current.hosted).toBe(true));
  });

  test("reads nothing without an artifact", () => {
    const { result } = renderState(null);
    expect(result.current.hosted).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("a read that the server refuses ends a page that ran", async () => {
    fetchMock.mockResolvedValueOnce(json({ hosted: true }));
    const { result } = renderState(ARTIFACT_ID);
    await waitFor(() => expect(result.current.hosted).toBe(true));

    // The admin turned hosted pages off.
    fetchMock.mockResolvedValueOnce(
      json({ detail: "Published artifacts are turned off." }, 403)
    );
    await act(async () => {
      await result.current.mutate(SWR_KEYS.hostedPageState(ARTIFACT_ID));
    });
    await waitFor(() => expect(result.current.hosted).toBe(false));
  });

  test("a read that fails without an answer keeps the last state", async () => {
    fetchMock.mockResolvedValueOnce(json({ hosted: true }));
    const { result } = renderState(ARTIFACT_ID);
    await waitFor(() => expect(result.current.hosted).toBe(true));

    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await act(async () => {
      await result.current.mutate(SWR_KEYS.hostedPageState(ARTIFACT_ID));
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(result.current.hosted).toBe(true);
  });
});

describe("useSetChatArtifactHosted", () => {
  afterEach(() => jest.restoreAllMocks());

  test("a stop drops the shares that the app's cache has of the page", async () => {
    const fetchMock = jest.spyOn(global, "fetch");
    const sharesKey = SWR_KEYS.hostedPageShares(ARTIFACT_ID);
    const { result } = renderHook(() => ({
      setHosted: useSetChatArtifactHosted(),
      config: useSWRConfig(),
    }));
    await act(async () => {
      await result.current.config.mutate(
        sharesKey,
        { users: [], groups: [{ group_id: 7, name: "Sales", role: "VIEWER" }] },
        { revalidate: false }
      );
    });
    expect(result.current.config.cache.get(sharesKey)?.data).toBeDefined();

    fetchMock.mockResolvedValueOnce(json(null));
    await act(async () => {
      await result.current.setHosted(ARTIFACT_ID, false);
    });
    expect(result.current.config.cache.get(sharesKey)?.data).toBeUndefined();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("usePageData", () => {
  const CALL = { type: "runRequest", id: 1, name: "open_issues" } as const;
  const copy = messages.chat.hostedPage.dataRequest.error;
  const open = new AbortController().signal;

  afterEach(() => jest.restoreAllMocks());

  async function refusal(reason?: string, cause?: string) {
    // POST /api/chat/pages/{id}/requests/{name}/run
    jest
      .spyOn(global, "fetch")
      .mockResolvedValueOnce(
        json(
          { error_code: "CONFLICT", detail: "Server text", reason, cause },
          409
        )
      );
    const { result } = renderHook(() => usePageData(ARTIFACT_ID, 2));
    const outcome = (await result.current!(CALL, open)) as PageRequestOutcome;
    jest.restoreAllMocks();
    if (outcome.ok) throw new Error("The call was not refused");
    return outcome.error.message;
  }

  test("answers nothing without a page", () => {
    const { result } = renderHook(() => usePageData(null, 2));
    expect(result.current).toBeNull();
  });

  test("runs a data request for the version that the frame shows", async () => {
    const fetchMock = jest.spyOn(global, "fetch");
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock.mockResolvedValueOnce(
      json({ name: "open_issues", version: 2, result: 1, fetched_at: "now" })
    );
    const { result } = renderHook(() => usePageData(ARTIFACT_ID, 2));
    await expect(result.current!(CALL, open)).resolves.toEqual({
      ok: true,
      result: { result: 1, fetchedAt: "now" },
    });
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/chat/pages/${ARTIFACT_ID}/requests/open_issues/run`,
      expect.objectContaining({ body: JSON.stringify({ version: 2 }) })
    );
  });

  test("many calls of an old version ask for one reload of the page", async () => {
    // POST /api/chat/pages/{id}/requests/{name}/run
    jest
      .spyOn(global, "fetch")
      .mockImplementation(async () =>
        json({ error_code: "CONFLICT", reason: "stale_version" }, 409)
      );
    const onStale = jest.fn();
    const { result } = renderHook(() => usePageData(ARTIFACT_ID, 2, onStale));
    for (let call = 0; call < 3; call++)
      await expect(result.current!(CALL, open)).resolves.toMatchObject({
        error: { code: "stale_version" },
      });
    expect(onStale).toHaveBeenCalledTimes(1);
  });

  test("each failure of a data request has its own text, and never the server's", async () => {
    const texts = [
      await refusal("unknown_request"),
      await refusal("failed"),
      await refusal("too_large"),
      await refusal("stale_version"),
      await refusal(),
      await refusal("stopped"),
    ];
    expect(texts).toEqual([
      copy.unknownRequest,
      copy.failed,
      copy.tooLarge,
      copy.staleVersion,
      copy.unavailable,
      copy.stopped.other,
    ]);
    for (const cause of PAGE_REQUEST_STOP_CAUSES)
      texts.push(await refusal("stopped", cause));
    expect(new Set(texts).size).toBe(6 + PAGE_REQUEST_STOP_CAUSES.length);
    expect(texts.slice(6).sort()).toEqual(
      Object.entries(copy.stopped)
        .filter(([key]) => key !== "other")
        .map(([, text]) => text)
        .sort()
    );
  });
});
