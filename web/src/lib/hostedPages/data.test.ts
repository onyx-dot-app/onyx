import { answerPageData, earlierVersionPageData } from "@/lib/hostedPages/data";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const DATA = `/api/chat/pages/${ARTIFACT_ID}/data`;
const UPDATED_AT = "2026-12-29T18:00:00Z";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

function refused(error_code: string, detail: string, status: number): Response {
  return json({ error_code, detail }, status);
}

describe("answerPageData", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => jest.restoreAllMocks());

  test("lists the names of the page's saved values", async () => {
    // GET /api/chat/pages/{id}/data
    fetchMock.mockResolvedValueOnce(
      json([{ name: "tasks", revision: 4, size: 12, updated_at: UPDATED_AT }])
    );
    await expect(
      answerPageData(ARTIFACT_ID, { type: "listData", id: 1 })
    ).resolves.toEqual({
      ok: true,
      result: [{ name: "tasks", revision: 4, size: 12, updatedAt: UPDATED_AT }],
    });
    expect(fetchMock).toHaveBeenCalledWith(DATA);
  });

  test("reads one value, and null for a name that has none", async () => {
    // GET /api/chat/pages/{id}/data/{name}
    fetchMock.mockResolvedValueOnce(
      json({
        name: "team:tasks",
        value: ["a"],
        revision: 4,
        size: 5,
        updated_at: UPDATED_AT,
      })
    );
    await expect(
      answerPageData(ARTIFACT_ID, {
        type: "getData",
        id: 1,
        name: "team:tasks",
      })
    ).resolves.toEqual({
      ok: true,
      result: { value: ["a"], revision: 4, updatedAt: UPDATED_AT },
    });
    expect(fetchMock).toHaveBeenCalledWith(`${DATA}/team%3Atasks`);

    // GET /api/chat/pages/{id}/data/{name}
    fetchMock.mockResolvedValueOnce(json(null));
    await expect(
      answerPageData(ARTIFACT_ID, { type: "getData", id: 2, name: "none" })
    ).resolves.toEqual({ ok: true, result: null });
  });

  test("writes a value with the revision that the page read", async () => {
    // PUT /api/chat/pages/{id}/data/{name}
    fetchMock.mockResolvedValueOnce(
      json({ name: "tasks", revision: 5, size: 9, updated_at: UPDATED_AT })
    );
    await expect(
      answerPageData(ARTIFACT_ID, {
        type: "setData",
        id: 1,
        name: "tasks",
        json: '["a", "b"]',
        revision: 4,
      })
    ).resolves.toEqual({
      ok: true,
      result: { revision: 5, updatedAt: UPDATED_AT },
    });
    expect(fetchMock).toHaveBeenCalledWith(`${DATA}/tasks`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: '{"value":["a","b"],"revision":4}',
    });
  });

  test("deletes a value at the revision that the page read", async () => {
    // DELETE /api/chat/pages/{id}/data/{name}
    fetchMock.mockResolvedValueOnce(json(null));
    await expect(
      answerPageData(ARTIFACT_ID, {
        type: "deleteData",
        id: 1,
        name: "tasks",
        revision: 4,
      })
    ).resolves.toEqual({ ok: true, result: null });
    expect(fetchMock).toHaveBeenCalledWith(`${DATA}/tasks?revision=4`, {
      method: "DELETE",
    });
  });

  test("a refused stale write comes with the value as it is now", async () => {
    const detail = '"tasks" changed after revision 4. It is at revision 6 now.';
    const stale = {
      type: "setData" as const,
      id: 1,
      name: "tasks",
      json: "[]",
      revision: 4,
    };
    // PUT /api/chat/pages/{id}/data/{name}
    fetchMock.mockResolvedValueOnce(refused("CONFLICT", detail, 409));
    // GET /api/chat/pages/{id}/data/{name}
    fetchMock.mockResolvedValueOnce(
      json({
        name: "tasks",
        value: ["c"],
        revision: 6,
        size: 5,
        updated_at: UPDATED_AT,
      })
    );
    await expect(answerPageData(ARTIFACT_ID, stale)).resolves.toEqual({
      ok: false,
      error: {
        code: "conflict",
        message: detail,
        current: { value: ["c"], revision: 6, updatedAt: UPDATED_AT },
      },
    });
    expect(fetchMock).toHaveBeenLastCalledWith(`${DATA}/tasks`);

    // DELETE /api/chat/pages/{id}/data/{name}, of a value that another
    // user deleted and nobody saved again
    fetchMock.mockResolvedValueOnce(refused("CONFLICT", detail, 409));
    // GET /api/chat/pages/{id}/data/{name}
    fetchMock.mockResolvedValueOnce(json(null));
    await expect(
      answerPageData(ARTIFACT_ID, {
        type: "deleteData",
        id: 2,
        name: "tasks",
        revision: 4,
      })
    ).resolves.toEqual({
      ok: false,
      error: { code: "conflict", message: detail, current: null },
    });

    // PUT, then a GET that fails
    fetchMock.mockResolvedValueOnce(refused("CONFLICT", detail, 409));
    fetchMock.mockResolvedValueOnce(
      refused("NOT_FOUND", "Artifact not found", 404)
    );
    await expect(answerPageData(ARTIFACT_ID, stale)).resolves.toEqual({
      ok: false,
      error: { code: "unavailable", message: "Artifact not found" },
    });
  });

  test("names each refusal for the page's code", async () => {
    const write = {
      type: "setData" as const,
      id: 1,
      name: "tasks",
      json: "1",
      revision: null,
    };
    for (const [response, error] of [
      [
        refused("INSUFFICIENT_PERMISSIONS", "You cannot change it.", 403),
        { code: "read_only", message: "You cannot change it." },
      ],
      [
        refused("FEATURE_DISABLED", "Published artifacts are turned off.", 403),
        { code: "unavailable", message: "Published artifacts are turned off." },
      ],
      [
        refused("PAYLOAD_TOO_LARGE", "At most 5 MiB.", 413),
        { code: "too_large", message: "At most 5 MiB." },
      ],
      [
        refused("INVALID_INPUT", "At most 64 levels.", 400),
        { code: "invalid", message: "At most 64 levels." },
      ],
      [
        refused("NOT_FOUND", "Artifact not found", 404),
        { code: "unavailable", message: "Artifact not found" },
      ],
    ] as const) {
      // PUT /api/chat/pages/{id}/data/{name}
      fetchMock.mockResolvedValueOnce(response);
      await expect(answerPageData(ARTIFACT_ID, write)).resolves.toEqual({
        ok: false,
        error,
      });
    }
    const unavailable = {
      ok: false,
      error: {
        code: "unavailable",
        message: "The data is not available now.",
      },
    };
    // A request that does not reach the server
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(answerPageData(ARTIFACT_ID, write)).resolves.toEqual(
      unavailable
    );
    // PUT /api/chat/pages/{id}/data/{name}, with an answer that is not JSON:
    // the value was good
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => JSON.parse("<html>Bad gateway</html>"),
    } as Response);
    await expect(answerPageData(ARTIFACT_ID, write)).resolves.toEqual(
      unavailable
    );
  });

  test("refuses text that is not JSON with no request", async () => {
    await expect(
      answerPageData(ARTIFACT_ID, {
        type: "setData",
        id: 1,
        name: "tasks",
        json: '1,"revision":null,"extra":{',
        revision: 4,
      })
    ).resolves.toEqual({
      ok: false,
      error: { code: "invalid", message: "A saved value must be JSON." },
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("earlierVersionPageData", () => {
  const frameGone = new AbortController().signal;

  test("answers a read as the page's own handler does", async () => {
    const handler = jest.fn(async () => ({ ok: true as const, result: null }));
    const read = { type: "getData" as const, id: 1, name: "tasks" };
    await expect(
      earlierVersionPageData(handler)(read, frameGone)
    ).resolves.toEqual({ ok: true, result: null });
    expect(handler).toHaveBeenCalledWith(read, frameGone);
  });

  test.each([
    { type: "setData" as const, id: 1, name: "tasks", json: "1", revision: 4 },
    { type: "deleteData" as const, id: 1, name: "tasks", revision: 4 },
  ])("refuses a $type with no request", async (change) => {
    const handler = jest.fn();
    await expect(
      earlierVersionPageData(handler)(change, frameGone)
    ).resolves.toEqual({
      ok: false,
      error: {
        code: "read_only",
        message: "An earlier version cannot change the saved data.",
      },
    });
    expect(handler).not.toHaveBeenCalled();
  });
});
