import type { PageRequestsReview } from "@onyx-ai/shared/api";
import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { makePageRequestsReview } from "@tests/setup/pageRequestsTestUtils";
import { useSWRConfig } from "swr";
import messages from "@/i18n/messages/en.json";
import {
  PAGE_REQUEST_STOP_CAUSES,
  type PageRequestsAsk,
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
  const REQUESTS = `/api/chat/pages/${ARTIFACT_ID}/requests`;
  const RUN = `${REQUESTS}/open_issues/run`;
  const DATA = `/api/chat/pages/${ARTIFACT_ID}/data`;
  const CALL = { type: "runRequest", id: 1, name: "open_issues" } as const;
  const RESULT = {
    name: "open_issues",
    version: 2,
    result: 1,
    fetched_at: "now",
  };
  const ANSWER = { ok: true, result: { result: 1, fetchedAt: "now" } };
  const ALLOWED = makePageRequestsReview({ version: 2 });
  const NOT_ALLOWED = makePageRequestsReview({ version: 2, approved: false });
  const copy = messages.chat.hostedPage.dataRequest.error;
  const open = new AbortController().signal;

  afterEach(() => jest.restoreAllMocks());

  /** What answers the frame of the page's `version`, and the mock that gets
   * the question of its data requests. */
  function pageData(version: number | null = 2, onStale?: () => void) {
    const showAsk = jest.fn<void, [PageRequestsAsk | null]>();
    const { result } = renderHook(() =>
      usePageData(ARTIFACT_ID, version, showAsk, onStale)
    );
    const answer = result.current;
    if (answer === null) throw new Error("The page answers nothing");
    return { answer, showAsk };
  }

  /** The question that shows after `shown` calls of `showAsk`. */
  async function question(
    showAsk: jest.Mock<void, [PageRequestsAsk | null]>,
    shown = 0
  ) {
    await waitFor(() => expect(showAsk).toHaveBeenCalledTimes(shown + 1));
    const ask = showAsk.mock.lastCall?.[0];
    if (!ask) throw new Error("No question shows");
    return ask;
  }

  function requestsTo(
    fetchMock: ReturnType<typeof mockFetch>,
    url: string
  ): number {
    return fetchMock.mock.calls.filter(([input]) => input === url).length;
  }

  /** The server of a page with `review`, whose data request gives a
   * result. `routes` are more routes, or others for the same ones. */
  function serve(
    review: PageRequestsReview,
    routes: Parameters<typeof mockFetch>[0] = {}
  ) {
    return mockFetch({
      // GET /api/chat/pages/{id}/requests
      [REQUESTS]: review,
      // POST /api/chat/pages/{id}/requests/{name}/run
      [`POST ${RUN}`]: RESULT,
      ...routes,
    });
  }

  async function refusal(reason?: string, cause?: string) {
    serve(ALLOWED, {
      [`POST ${RUN}`]: json(
        { error_code: "CONFLICT", detail: "Server text", reason, cause },
        409
      ),
    });
    const outcome = await pageData().answer(CALL, open);
    jest.restoreAllMocks();
    if (outcome.ok) throw new Error("The call was not refused");
    return outcome.error.message;
  }

  test("answers nothing without a page", () => {
    const { result } = renderHook(() => usePageData(null, 2, jest.fn()));
    expect(result.current).toBeNull();
  });

  test("runs a data request for the version that the frame shows", async () => {
    const fetchMock = serve(ALLOWED);
    const { answer, showAsk } = pageData();
    await expect(answer(CALL, open)).resolves.toEqual(ANSWER);
    expect(requestBody(fetchMock, "POST", RUN)).toEqual({ version: 2 });
    // The user allowed the list, and each request of it runs.
    expect(showAsk).not.toHaveBeenCalled();
  });

  test("the first data request of a frame waits for the user's answer about the page's list", async () => {
    const fetchMock = serve(NOT_ALLOWED);
    const { answer, showAsk } = pageData();
    const answered = answer(CALL, open);
    const ask = await question(showAsk);
    expect(ask).toMatchObject({ artifactId: ARTIFACT_ID, review: NOT_ALLOWED });
    expect(requestsTo(fetchMock, RUN)).toBe(0);

    ask.done();
    await expect(answered).resolves.toEqual(ANSWER);
    expect(requestsTo(fetchMock, RUN)).toBe(1);
  });

  test("the next data requests of the frame wait for the same question", async () => {
    const fetchMock = serve(NOT_ALLOWED);
    const { answer, showAsk } = pageData();
    const first = answer(CALL, open);
    const second = answer({ ...CALL, id: 2 }, open);
    const ask = await question(showAsk);
    expect(requestsTo(fetchMock, RUN)).toBe(0);

    ask.done();
    await expect(Promise.all([first, second])).resolves.toEqual([
      ANSWER,
      ANSWER,
    ]);
    // A call after the answer asks nothing more.
    await expect(answer({ ...CALL, id: 3 }, open)).resolves.toEqual(ANSWER);
    expect(showAsk.mock.calls).toEqual([[ask], [null]]);
    expect(requestsTo(fetchMock, REQUESTS)).toBe(1);
    expect(requestsTo(fetchMock, RUN)).toBe(3);
  });

  test("a data request of another frame asks again", async () => {
    const fetchMock = serve(NOT_ALLOWED);
    const { answer, showAsk } = pageData();
    const first = answer(CALL, open);
    (await question(showAsk)).done();
    await first;

    // The page loads again in a new frame.
    const second = answer(CALL, new AbortController().signal);
    const again = await question(showAsk, 2);
    expect(requestsTo(fetchMock, RUN)).toBe(1);
    again.done();
    await expect(second).resolves.toEqual(ANSWER);
    expect(requestsTo(fetchMock, REQUESTS)).toBe(2);
  });

  const ENTRY = { name: "tasks", revision: 3, size: 2, updated_at: "now" };

  test.each([
    { saved: { type: "listData", id: 2 } as const, route: DATA, body: [ENTRY] },
    {
      saved: { type: "getData", id: 2, name: "tasks" } as const,
      route: `${DATA}/tasks`,
      body: { ...ENTRY, value: [] },
    },
    {
      saved: {
        type: "setData",
        id: 2,
        name: "tasks",
        json: "[]",
        revision: 2,
      } as const,
      route: `PUT ${DATA}/tasks`,
      body: ENTRY,
    },
    {
      saved: {
        type: "deleteData",
        id: 2,
        name: "tasks",
        revision: 3,
      } as const,
      route: `DELETE ${DATA}/tasks?revision=3`,
      body: null,
    },
  ])(
    "the saved data call $saved.type does not wait for the question",
    async ({ saved, route, body }) => {
      // `route` is the one of the saved data call.
      const fetchMock = serve(NOT_ALLOWED, { [route]: body });
      const { answer, showAsk } = pageData();
      const answered = answer(CALL, open);
      const ask = await question(showAsk);

      await expect(answer(saved, open)).resolves.toMatchObject({ ok: true });
      expect(requestsTo(fetchMock, RUN)).toBe(0);
      ask.done();
      await expect(answered).resolves.toEqual(ANSWER);
    }
  );

  test("a frame that only uses its saved data is asked nothing", async () => {
    // GET /api/chat/pages/{id}/data
    const fetchMock = mockFetch({ [DATA]: [ENTRY] });
    const { answer, showAsk } = pageData();
    await expect(
      answer({ type: "listData", id: 1 }, open)
    ).resolves.toMatchObject({ ok: true });
    expect(fetchMock.mock.calls).toEqual([[DATA]]);
    expect(showAsk).not.toHaveBeenCalled();
  });

  test("a frame with no version asks nothing and runs nothing", async () => {
    const fetchMock = mockFetch({});
    const { answer, showAsk } = pageData(null);
    await expect(answer(CALL, open)).resolves.toEqual({
      ok: false,
      error: { code: "unavailable", message: copy.unavailable },
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(showAsk).not.toHaveBeenCalled();
  });

  test("many calls of an old version ask for one reload of the page", async () => {
    serve(ALLOWED, {
      [`POST ${RUN}`]: () =>
        json({ error_code: "CONFLICT", reason: "stale_version" }, 409),
    });
    const onStale = jest.fn();
    const { answer } = pageData(2, onStale);
    for (let call = 0; call < 3; call++)
      await expect(answer(CALL, open)).resolves.toMatchObject({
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
