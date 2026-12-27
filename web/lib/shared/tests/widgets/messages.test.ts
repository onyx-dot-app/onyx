import {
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
