import { readFileSync } from "fs";
import { resolve } from "path";
import {
  PAGE_DATA_NAME,
  PAGE_DATA_VALUE_MAX_CHARACTERS,
  PAGE_REQUEST_NAME,
  parseWidgetPayload,
  WIDGET_MAX_HEIGHT,
  WIDGET_MIN_HEIGHT,
  WIDGET_PROMPT_MAX_CHARACTERS,
} from "@onyx-ai/shared/widgets";

const SECRET = "frame-secret";

function fromFrame(data: unknown) {
  return parseWidgetPayload(
    typeof data === "object" && data !== null && !Array.isArray(data)
      ? { secret: SECRET, ...data }
      : data,
    SECRET,
    URL
  );
}

describe("parseWidgetPayload", () => {
  test("rejects a forged secret", () => {
    expect(fromFrame({ type: "ready", secret: "other" })).toBeNull();
  });
  test("reads each message type from its frame's bridge", () => {
    for (const type of ["ready", "alive", "leaving", "error"]) {
      expect(fromFrame({ type })).toEqual({ type });
    }
    expect(fromFrame({ type: "size", height: 240.2 })).toEqual({
      type: "size",
      height: 241,
      drawn: true,
    });
    expect(fromFrame({ type: "prompt", text: " Budget: 40% " })).toEqual({
      type: "prompt",
      text: "Budget: 40%",
    });
  });

  test("refuses an unknown type and a wrong shape", () => {
    expect(fromFrame({ type: "theme", mode: "dark" })).toBeNull();
    expect(fromFrame("ready")).toBeNull();
    expect(fromFrame(null)).toBeNull();
    expect(fromFrame([{ type: "ready" }])).toBeNull();
    expect(fromFrame({ type: "ready", extra: 1 })).toBeNull();
    expect(fromFrame({ type: "error", message: "Boom" })).toBeNull();
    expect(fromFrame({ type: "size", height: "100" })).toBeNull();
    expect(fromFrame({ type: "size", height: Infinity })).toBeNull();
    expect(fromFrame({ type: "size" })).toBeNull();
    expect(fromFrame({ type: "prompt", text: ["a"] })).toBeNull();
    expect(fromFrame({ type: "prompt", text: "a", send: true })).toBeNull();
  });

  test("refuses a payload that is too large", () => {
    expect(fromFrame({ type: "prompt", text: "a".repeat(100_000) })).toBeNull();
  });

  test("limits the height to the frame's range", () => {
    // Content with no height has drawn nothing yet.
    expect(fromFrame({ type: "size", height: 0 })).toEqual({
      type: "size",
      height: WIDGET_MIN_HEIGHT,
      drawn: false,
    });
    expect(fromFrame({ type: "size", height: 99_999 })).toEqual({
      type: "size",
      height: WIDGET_MAX_HEIGHT,
      drawn: true,
    });
  });

  test("removes invisible and direction characters from a prompt", () => {
    const hidden =
      "Pay\u200B \u202Eyou\u202C\u2066 now\u2069\uFEFF\u00AD\u3164\uFE0F" +
      // "ignore" in Unicode tag characters
      String.fromCodePoint(
        ..."ignore".split("").map((c) => 0xe0000 + c.charCodeAt(0))
      ) +
      "\u0007\u009B\r\nok\tdone";
    expect(fromFrame({ type: "prompt", text: hidden })).toEqual({
      type: "prompt",
      text: "Pay you now\nok done",
    });
  });

  test("collapses blank lines and spaces, so no text hides below the fold", () => {
    expect(
      fromFrame({
        type: "prompt",
        text: `Plan it${"\n".repeat(200)}   hidden    order \n \n\n end`,
      })
    ).toEqual({ type: "prompt", text: "Plan it\n\nhidden order\n\nend" });
  });

  test("refuses a prompt that is empty or too long once cleaned", () => {
    expect(fromFrame({ type: "prompt", text: "\u200B \u2066" })).toBeNull();
    expect(
      fromFrame({
        type: "prompt",
        text: "a".repeat(WIDGET_PROMPT_MAX_CHARACTERS),
      })
    ).toEqual({
      type: "prompt",
      text: "a".repeat(WIDGET_PROMPT_MAX_CHARACTERS),
    });
    expect(
      fromFrame({
        type: "prompt",
        text: "a".repeat(WIDGET_PROMPT_MAX_CHARACTERS + 1),
      })
    ).toBeNull();
    // Hidden characters do not count toward the limit.
    expect(
      fromFrame({
        type: "prompt",
        text: "a".repeat(WIDGET_PROMPT_MAX_CHARACTERS) + "\u200B".repeat(50),
      })
    ).not.toBeNull();
  });

  test("reads a web link and refuses other schemes", () => {
    expect(
      fromFrame({ type: "link", url: " https://example.com/a?b=1\u200B " })
    ).toEqual({
      type: "link",
      url: "https://example.com/a?b=1",
    });
    expect(fromFrame({ type: "link", url: "http://example.com" })).toEqual({
      type: "link",
      url: "http://example.com/",
    });
    for (const url of [
      "javascript:alert(1)",
      "data:text/html,<p>x</p>",
      "file:///etc/passwd",
      "not a url",
      `https://example.com/${"a".repeat(3000)}`,
    ])
      expect(fromFrame({ type: "link", url })).toBeNull();
  });
});

test("only a true keyboard flag on a user action may request native confirmation", () => {
  expect(fromFrame({ type: "prompt", text: "send", keyboard: true })).toEqual({
    type: "prompt",
    text: "send",
    keyboard: true,
  });
  expect(
    fromFrame({ type: "link", url: "https://example.com", keyboard: "yes" })
  ).toBeNull();
  expect(fromFrame({ type: "ready", keyboard: true })).toBeNull();
  expect(fromFrame({ type: "unavailable" })).toEqual({ type: "unavailable" });
});

describe("a hosted page's saved data requests", () => {
  test("reads a hosted page's saved data requests", () => {
    for (const request of [
      { type: "listData", id: 0 },
      { type: "getData", id: 1, name: "tasks" },
      {
        type: "setData",
        id: 2,
        name: "team.tasks:2026-Q4_a",
        json: "[1]",
        revision: null,
      },
      { type: "setData", id: 3, name: "a".repeat(128), json: "1", revision: 7 },
      { type: "deleteData", id: 4, name: "tasks", revision: 7 },
    ])
      expect(fromFrame(request)).toEqual(request);
    const largest = "x".repeat(PAGE_DATA_VALUE_MAX_CHARACTERS);
    expect(
      fromFrame({
        type: "setData",
        id: 5,
        name: "tasks",
        json: largest,
        revision: null,
      })
    ).not.toBeNull();
    expect(
      fromFrame({
        type: "setData",
        id: 5,
        name: "tasks",
        json: `${largest}x`,
        revision: null,
      })
    ).toBeNull();
  });

  test("refuses a saved data request with a wrong id, name or revision", () => {
    for (const id of ["1", 1.5, -1, Number.MAX_SAFE_INTEGER + 1, NaN, null])
      expect(fromFrame({ type: "listData", id })).toBeNull();
    expect(fromFrame({ type: "listData" })).toBeNull();
    expect(fromFrame({ type: "listData", id: 1, name: "tasks" })).toBeNull();
    // A name is one path segment of the value's route, and no dot segment.
    for (const name of [
      "",
      ".",
      "..",
      "../pages",
      "a/b",
      "a%2Fb",
      "a b",
      "-a",
      "t\u00e2che",
      "a".repeat(129),
      5,
    ]) {
      expect(fromFrame({ type: "getData", id: 1, name })).toBeNull();
      expect(
        fromFrame({ type: "setData", id: 1, name, json: "1", revision: null })
      ).toBeNull();
      expect(
        fromFrame({ type: "deleteData", id: 1, name, revision: 1 })
      ).toBeNull();
    }
    const write = { type: "setData", id: 1, name: "tasks", json: "1" };
    expect(fromFrame(write)).toBeNull();
    expect(fromFrame({ ...write, json: [1], revision: null })).toBeNull();
    for (const revision of ["1", 1.5, -1, undefined]) {
      expect(fromFrame({ ...write, revision })).toBeNull();
      expect(
        fromFrame({ type: "deleteData", id: 1, name: "tasks", revision })
      ).toBeNull();
    }
    // A delete names the revision that it deletes.
    expect(
      fromFrame({ type: "deleteData", id: 1, name: "tasks", revision: null })
    ).toBeNull();
    expect(fromFrame({ ...write, revision: null, value: 1 })).toBeNull();
  });

  test("checks a saved value's name and size as the server does", () => {
    const server = readFileSync(
      resolve(__dirname, "../../../../../backend/onyx/db/hosted_page_data.py"),
      "utf8"
    );
    expect(server).toContain(
      `_NAME = re.compile(r"${PAGE_DATA_NAME.source.slice(1, -1)}")`
    );
    expect(server).toContain(
      `HOSTED_PAGE_DATA_VALUE_MAX_BYTES = ${PAGE_DATA_VALUE_MAX_CHARACTERS >> 20} * 1024 * 1024`
    );
  });
});

describe("a hosted page's call of a data request", () => {
  test("reads a call with an id and a request's name", () => {
    for (const name of ["open_issues", "a", `a${"1".repeat(63)}`]) {
      const call = { type: "runRequest", id: 3, name };
      expect(fromFrame(call)).toEqual(call);
    }
  });

  test("refuses a call with a wrong id or name, or with more than a name", () => {
    for (const id of ["1", 1.5, -1, null, undefined])
      expect(fromFrame({ type: "runRequest", id, name: "issues" })).toBeNull();
    // A name is one path segment of the run route.
    for (const name of [
      "",
      "Issues",
      "1st",
      "_a",
      "a-b",
      "a.b",
      "a/b",
      "..",
      "a b",
      `a${"1".repeat(64)}`,
      7,
      undefined,
    ])
      expect(fromFrame({ type: "runRequest", id: 1, name })).toBeNull();
    // The page names a request. What the request does is the server's.
    for (const extra of [
      { version: 1 },
      { arguments: { repo: "other" } },
      { action: "delete_issue" },
    ])
      expect(
        fromFrame({ type: "runRequest", id: 1, name: "issues", ...extra })
      ).toBeNull();
  });

  test("checks a request's name as the server does", () => {
    const server = readFileSync(
      resolve(
        __dirname,
        "../../../../../backend/onyx/integrations/page_requests.py"
      ),
      "utf8"
    );
    expect(server).toContain(`_NAME_PATTERN = r"${PAGE_REQUEST_NAME.source}"`);
  });
});
