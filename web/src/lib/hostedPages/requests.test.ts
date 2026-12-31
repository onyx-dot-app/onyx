import { readFileSync } from "node:fs";
import path from "node:path";
import type { PageRequestsReview } from "@onyx-ai/shared/api";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import {
  makePageRequest,
  makePageRequestsReview,
} from "@tests/setup/pageRequestsTestUtils";
import {
  answerPageRequest,
  askBeforeFirstRequest,
  canConnectAnApp,
  PAGE_REQUEST_MAX_TRIES,
  PAGE_REQUEST_REASON_CODES,
  PAGE_REQUEST_STOP_CAUSES,
  type PageRequestsAsk,
  type PageRequestTarget,
  waitsForItsApp,
} from "@/lib/hostedPages/requests";
import type { MemberIntegration } from "@/lib/integrations/types";

// The Onyx page's side of a hosted page's data request: the question before
// the first call, the one route that a call goes to, the asks after
// `in_progress`, and the page's code for each error.
const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const REQUESTS = `/api/chat/pages/${ARTIFACT_ID}/requests`;
const MEMBERS = "/api/integrations";
const RUN = `${REQUESTS}/open_issues/run`;
const CALL = { type: "runRequest", id: 4, name: "open_issues" } as const;
const FETCHED_AT = "2026-12-29T18:00:00Z";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

// The user's own sign-in is missing, and Connect starts it.
const GITHUB = makeMemberIntegration({ id: 1, name: "GitHub" });
const NOT_ALLOWED = makePageRequestsReview({ approved: false });
const NEEDS_SIGN_IN = makePageRequestsReview({
  requests: [makePageRequest({ cause: "not_connected" })],
});

describe("waitsForItsApp", () => {
  test("only a missing sign-in and an app that is off wait for the app", () => {
    const waiting = [null, ...PAGE_REQUEST_STOP_CAUSES].filter((cause) =>
      waitsForItsApp(makePageRequest({ cause }))
    );
    expect(waiting).toEqual(["no_access", "not_connected"]);
  });
});

describe("canConnectAnApp", () => {
  test.each<[string, PageRequestsReview, MemberIntegration[], boolean]>([
    ["a sign-in that the user can start is one", NEEDS_SIGN_IN, [GITHUB], true],
    [
      "an app that the user turned off is one",
      makePageRequestsReview({
        requests: [makePageRequest({ cause: "no_access" })],
      }),
      [
        makeMemberIntegration({
          id: 1,
          status: {
            state: "connected",
            reason: null,
            uses_organization_connection: true,
          },
          access: makeAccess({ reason: "turned_off", user_enabled: false }),
        }),
      ],
      true,
    ],
    [
      "a list whose requests all run has none",
      makePageRequestsReview(),
      [GITHUB],
      false,
    ],
    [
      "a cause that Connect does not fix is none",
      makePageRequestsReview({
        requests: [makePageRequest({ cause: "policy" })],
      }),
      [GITHUB],
      false,
    ],
    ["an app that is not in the user's list is none", NEEDS_SIGN_IN, [], false],
    [
      "another app of the user's list is none",
      NEEDS_SIGN_IN,
      [makeMemberIntegration({ id: 2 })],
      false,
    ],
    [
      "an app that is not available to the user is none",
      NEEDS_SIGN_IN,
      [
        makeMemberIntegration({
          id: 1,
          access: makeAccess({ state: "not_available", reason: "no_access" }),
        }),
      ],
      false,
    ],
    [
      "an app that the user has connected is none",
      NEEDS_SIGN_IN,
      [
        makeMemberIntegration({
          id: 1,
          access: makeAccess({ state: "connected", reason: null }),
        }),
      ],
      false,
    ],
    [
      "an Onyx login that only a new sign-in to Onyx fixes is none",
      NEEDS_SIGN_IN,
      [
        makeMemberIntegration({
          id: 1,
          auth_method: "onyx_login",
          access: makeAccess({ reason: "onyx_login_unavailable" }),
        }),
      ],
      false,
    ],
  ])("%s", (_title, review, members, expected) => {
    expect(canConnectAnApp(review, members)).toBe(expected);
  });

  test("one request that Connect fixes is enough", () => {
    const review = makePageRequestsReview({
      requests: [
        makePageRequest(),
        makePageRequest({ name: "pull_requests", cause: "policy" }),
        makePageRequest({
          name: "tickets",
          integration_id: 2,
          app: "Linear",
          cause: "not_connected",
        }),
      ],
    });
    expect(
      canConnectAnApp(review, [
        GITHUB,
        makeMemberIntegration({ id: 2, name: "Linear" }),
      ])
    ).toBe(true);
  });
});

describe("askBeforeFirstRequest", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;
  let show: jest.Mock<void, [PageRequestsAsk | null]>;
  // The signal of a frame that is still on the page.
  const open = new AbortController().signal;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
    show = jest.fn();
  });

  afterEach(() => jest.restoreAllMocks());

  /** Starts the ask for `frameGone` and waits for its question. */
  async function question(frameGone: AbortSignal = open) {
    const shown = new Promise<PageRequestsAsk | null>((resolve) =>
      show.mockImplementationOnce(resolve)
    );
    const ended = askBeforeFirstRequest(ARTIFACT_ID, frameGone, show);
    const ask = await shown;
    if (ask === null) throw new Error("The question ended before it showed");
    return { ask, ended };
  }

  /** Whether the ask still waits: one that ended wins the race. */
  async function waits(ended: Promise<void>): Promise<boolean> {
    const waiting = Symbol("waiting");
    return (await Promise.race([ended, Promise.resolve(waiting)])) === waiting;
  }

  test("a page with no data requests asks nothing", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(
      json(makePageRequestsReview({ approved: false, requests: [] }))
    );
    await askBeforeFirstRequest(ARTIFACT_ID, open, show);
    expect(show).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls).toEqual([[REQUESTS]]);
  });

  test("an allowed list whose requests all run asks nothing and reads no app", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(json(makePageRequestsReview()));
    await askBeforeFirstRequest(ARTIFACT_ID, open, show);
    expect(show).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls).toEqual([[REQUESTS]]);
  });

  test("a list that the user did not allow asks, and waits for the answer", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(json(NOT_ALLOWED));
    const { ask, ended } = await question();
    expect(ask).toEqual({
      artifactId: ARTIFACT_ID,
      review: NOT_ALLOWED,
      done: expect.any(Function),
    });
    await expect(waits(ended)).resolves.toBe(true);
    // Allow is the question, so what the user can connect does not count.
    expect(fetchMock.mock.calls).toEqual([[REQUESTS]]);
  });

  test("an allowed list asks while the user can connect one of its apps", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(json(NEEDS_SIGN_IN));
    // GET /api/integrations
    fetchMock.mockResolvedValueOnce(json([GITHUB]));
    const { ask, ended } = await question();
    expect(ask.review).toEqual(NEEDS_SIGN_IN);
    await expect(waits(ended)).resolves.toBe(true);
    expect(fetchMock.mock.calls).toEqual([[REQUESTS], [MEMBERS]]);
  });

  test.each<[string, MemberIntegration[]]>([
    ["is not in the user's list", []],
    [
      "is not available to the user",
      [
        makeMemberIntegration({
          id: 1,
          access: makeAccess({ state: "not_available", reason: "no_access" }),
        }),
      ],
    ],
  ])(
    "an allowed list asks nothing when the app to connect %s",
    async (_title, members) => {
      // GET /api/chat/pages/{id}/requests
      fetchMock.mockResolvedValueOnce(json(NEEDS_SIGN_IN));
      // GET /api/integrations
      fetchMock.mockResolvedValueOnce(json(members));
      await askBeforeFirstRequest(ARTIFACT_ID, open, show);
      expect(show).not.toHaveBeenCalled();
      expect(fetchMock.mock.calls).toEqual([[REQUESTS], [MEMBERS]]);
    }
  );

  test("a list that the user did not allow asks nothing when no answer makes a request run", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(
      json(
        makePageRequestsReview({
          approved: false,
          requests: [
            makePageRequest({ cause: "turned_off" }),
            makePageRequest({ name: "blocked", cause: "policy" }),
          ],
        })
      )
    );
    await askBeforeFirstRequest(ARTIFACT_ID, open, show);
    expect(show).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls).toEqual([[REQUESTS]]);
  });

  test.each<[string, MemberIntegration[], boolean]>([
    ["asks when the user can connect its app", [GITHUB], true],
    ["asks nothing when the user cannot connect its app", [], false],
  ])(
    "a list that the user did not allow and that needs an app %s",
    async (_title, members, asks) => {
      const review = { ...NEEDS_SIGN_IN, approved: false };
      // GET /api/chat/pages/{id}/requests
      fetchMock.mockResolvedValueOnce(json(review));
      // GET /api/integrations
      fetchMock.mockResolvedValueOnce(json(members));
      if (asks) expect((await question()).ask.review).toEqual(review);
      else await askBeforeFirstRequest(ARTIFACT_ID, open, show);
      expect(show).toHaveBeenCalledTimes(asks ? 1 : 0);
      expect(fetchMock.mock.calls).toEqual([[REQUESTS], [MEMBERS]]);
    }
  );

  test("a second end of the question changes nothing", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(json(NOT_ALLOWED));
    const { ask, ended } = await question();
    ask.done();
    ask.done();
    await ended;
    expect(show.mock.calls).toEqual([[ask], [null]]);
  });

  test("a review that does not load asks nothing", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock
      .mockResolvedValueOnce(json({ detail: "Server text" }, 500))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await askBeforeFirstRequest(ARTIFACT_ID, open, show);
    await askBeforeFirstRequest(ARTIFACT_ID, open, show);
    expect(show).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls).toEqual([[REQUESTS], [REQUESTS]]);
  });

  test("a list of the user's apps that does not load asks nothing", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(json(NEEDS_SIGN_IN));
    // GET /api/integrations
    fetchMock.mockResolvedValueOnce(json({ detail: "Server text" }, 500));
    await askBeforeFirstRequest(ARTIFACT_ID, open, show);
    expect(show).not.toHaveBeenCalled();
  });

  test("done ends the question and takes it off the page", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(json(NOT_ALLOWED));
    const frame = new AbortController();
    const { ask, ended } = await question(frame.signal);
    ask.done();
    await ended;
    expect(show.mock.calls).toEqual([[ask], [null]]);
    // The frame that goes later has no question to end.
    frame.abort();
    expect(show).toHaveBeenCalledTimes(2);
  });

  test("a frame that goes away ends the question and takes it off the page", async () => {
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockResolvedValueOnce(json(NOT_ALLOWED));
    const frame = new AbortController();
    const { ask, ended } = await question(frame.signal);
    frame.abort();
    await ended;
    expect(show.mock.calls).toEqual([[ask], [null]]);
  });

  test("a frame that goes away before the review loads gets no question", async () => {
    const frame = new AbortController();
    // GET /api/chat/pages/{id}/requests
    fetchMock.mockImplementationOnce(async () => {
      frame.abort();
      return json(NOT_ALLOWED);
    });
    await askBeforeFirstRequest(ARTIFACT_ID, frame.signal, show);
    expect(show).not.toHaveBeenCalled();
  });
});

function refused(status: number, reason?: string, cause?: string): Response {
  return json(
    { error_code: "CONFLICT", detail: "Server text", reason, cause },
    status
  );
}

describe("answerPageRequest", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;
  let onStale: jest.Mock;
  let target: PageRequestTarget;
  // The signal of a frame that is still on the page.
  const open = new AbortController().signal;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
    onStale = jest.fn();
    target = {
      artifactId: ARTIFACT_ID,
      version: 3,
      onStale,
      describe: (code, cause) => `text:${code}:${cause ?? ""}`,
    };
  });

  afterEach(() => jest.restoreAllMocks());

  test("runs the request of the page's version and gives its result", async () => {
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock.mockResolvedValueOnce(
      json({
        name: "open_issues",
        version: 3,
        result: [{ title: "Fix it" }],
        fetched_at: FETCHED_AT,
      })
    );
    await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
      ok: true,
      result: { result: [{ title: "Fix it" }], fetchedAt: FETCHED_AT },
    });
    expect(fetchMock.mock.calls).toEqual([
      [
        RUN,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ version: 3 }),
          signal: open,
        },
      ],
    ]);
  });

  test("asks again while another run makes the call", async () => {
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock
      .mockResolvedValueOnce(refused(409, "in_progress"))
      .mockResolvedValueOnce(refused(409, "in_progress"))
      .mockResolvedValueOnce(
        json({
          name: "open_issues",
          version: 3,
          result: 7,
          fetched_at: FETCHED_AT,
        })
      );
    await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
      ok: true,
      result: { result: 7, fetchedAt: FETCHED_AT },
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  test("stops asking at the limit and answers busy", async () => {
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock.mockImplementation(async () => refused(409, "in_progress"));
    await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
      ok: false,
      error: { code: "busy", message: "text:busy:" },
    });
    expect(fetchMock).toHaveBeenCalledTimes(PAGE_REQUEST_MAX_TRIES);
  });

  test("stops asking when the frame goes away", async () => {
    const frame = new AbortController();
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock.mockImplementation(async () => {
      if (fetchMock.mock.calls.length === 2) frame.abort();
      return refused(409, "in_progress");
    });
    await answerPageRequest(target, CALL, frame.signal);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0]![1]).toMatchObject({ signal: frame.signal });
  });

  test("a frame that is gone runs nothing", async () => {
    const frame = new AbortController();
    frame.abort();
    await answerPageRequest(target, CALL, frame.signal);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test.each([
    [404, "unknown_request", "unknown_request"],
    [502, "failed", "failed"],
    [504, "failed", "failed"],
    [502, "too_large", "too_large"],
  ])(
    "a %i with the reason %s is the code %s, with no second ask",
    async (status, reason, code) => {
      // POST /api/chat/pages/{id}/requests/{name}/run
      fetchMock.mockResolvedValueOnce(refused(status, reason));
      await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
        ok: false,
        error: { code, message: `text:${code}:` },
      });
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(onStale).not.toHaveBeenCalled();
    }
  );

  test.each(PAGE_REQUEST_STOP_CAUSES)(
    "a request that is stopped for %s gives the cause and its own text",
    async (cause) => {
      // POST /api/chat/pages/{id}/requests/{name}/run
      fetchMock.mockResolvedValueOnce(refused(409, "stopped", cause));
      await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
        ok: false,
        error: { code: "stopped", message: `text:stopped:${cause}`, cause },
      });
    }
  );

  test("a stop with a cause that this page does not know is a stop with no cause", async () => {
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock.mockResolvedValueOnce(refused(409, "stopped", "a_new_cause"));
    await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
      ok: false,
      error: { code: "stopped", message: "text:stopped:" },
    });
  });

  test("a cause counts only with the reason stopped", async () => {
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock.mockResolvedValueOnce(refused(502, "failed", "policy"));
    await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
      ok: false,
      error: { code: "failed", message: "text:failed:" },
    });
  });

  test("an older version tells the page's view, and the call fails", async () => {
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock.mockResolvedValueOnce(refused(409, "stale_version"));
    await expect(answerPageRequest(target, CALL, open)).resolves.toEqual({
      ok: false,
      error: { code: "stale_version", message: "text:stale_version:" },
    });
    expect(onStale).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("a refusal with no reason, or no answer, is unavailable", async () => {
    const unavailable = {
      ok: false,
      error: { code: "unavailable", message: "text:unavailable:" },
    };
    // POST /api/chat/pages/{id}/requests/{name}/run
    fetchMock
      .mockResolvedValueOnce(refused(404))
      .mockResolvedValueOnce(refused(403))
      .mockResolvedValueOnce(refused(409, "a_new_reason"))
      // A name of every object is no reason.
      .mockResolvedValueOnce(refused(409, "constructor"))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));
    for (let call = 0; call < 5; call++)
      await expect(answerPageRequest(target, CALL, open)).resolves.toEqual(
        unavailable
      );
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  test("a frame whose version is not known runs nothing", async () => {
    await expect(
      answerPageRequest({ ...target, version: null }, CALL, open)
    ).resolves.toEqual({
      ok: false,
      error: { code: "unavailable", message: "text:unavailable:" },
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("has a code for each reason and cause that the server can give", () => {
    const server = readFileSync(
      path.join(
        __dirname,
        "../../../../backend/onyx/integrations/page_requests.py"
      ),
      "utf8"
    );
    const values = (name: string) => {
      const body = new RegExp(
        `class ${name}\\(str, Enum\\):\\n([\\s\\S]*?)\\n\\n\\n`
      ).exec(server)![1]!;
      const found = Array.from(
        body.matchAll(/^ {4}[A-Z0-9_]+ = "([^"]+)"$/gm),
        ([, value]) => value!
      );
      // A member that the pattern does not read fails here.
      expect(found).toHaveLength(body.match(/^ {4}\w+ = /gm)!.length);
      return found;
    };
    expect(values("PageRequestErrorReason").sort()).toEqual(
      Object.keys(PAGE_REQUEST_REASON_CODES).sort()
    );
    expect(values("PageRequestStopCause").sort()).toEqual(
      [...PAGE_REQUEST_STOP_CAUSES].sort()
    );
  });
});
