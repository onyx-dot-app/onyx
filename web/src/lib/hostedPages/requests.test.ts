import { readFileSync } from "node:fs";
import path from "node:path";
import {
  answerPageRequest,
  PAGE_REQUEST_MAX_TRIES,
  PAGE_REQUEST_REASON_CODES,
  PAGE_REQUEST_STOP_CAUSES,
  type PageRequestTarget,
} from "@/lib/hostedPages/requests";

// The Onyx page's side of a hosted page's data request: the one route that
// it calls, the asks after `in_progress`, and the page's code for each error.
const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const RUN = `/api/chat/pages/${ARTIFACT_ID}/requests/open_issues/run`;
const CALL = { type: "runRequest", id: 4, name: "open_issues" } as const;
const FETCHED_AT = "2026-12-29T18:00:00Z";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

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
