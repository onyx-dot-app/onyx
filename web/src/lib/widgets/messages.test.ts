import {
  parseWidgetMessage,
  WIDGET_MAX_HEIGHT,
  WIDGET_MIN_HEIGHT,
  WIDGET_PROMPT_MAX_CHARACTERS,
} from "@/lib/widgets/messages";

const frame = {} as Window;

function fromFrame(data: unknown) {
  return parseWidgetMessage({ source: frame, origin: "null", data }, frame);
}

describe("parseWidgetMessage", () => {
  test("reads each message type from its frame", () => {
    expect(fromFrame({ type: "ready" })).toEqual({ type: "ready" });
    expect(fromFrame({ type: "size", height: 240.2 })).toEqual({
      type: "size",
      height: 241,
    });
    expect(fromFrame({ type: "error", message: "Boom\n  at line 2" })).toEqual({
      type: "error",
      message: "Boom",
    });
    expect(fromFrame({ type: "prompt", text: " Budget: 40% " })).toEqual({
      type: "prompt",
      text: "Budget: 40%",
    });
  });

  test("refuses a message from another source or origin", () => {
    const data = { type: "ready" };
    expect(
      parseWidgetMessage({ source: {} as Window, origin: "null", data }, frame)
    ).toBeNull();
    expect(
      parseWidgetMessage({ source: null, origin: "null", data }, frame)
    ).toBeNull();
    expect(
      parseWidgetMessage(
        { source: frame, origin: "https://onyx.example.com", data },
        frame
      )
    ).toBeNull();
    // A frame that is not mounted has no window.
    expect(
      parseWidgetMessage({ source: null, origin: "null", data }, null)
    ).toBeNull();
  });

  test("refuses an unknown type and a wrong shape", () => {
    expect(fromFrame({ type: "theme", mode: "dark" })).toBeNull();
    expect(fromFrame("ready")).toBeNull();
    expect(fromFrame(null)).toBeNull();
    expect(fromFrame([{ type: "ready" }])).toBeNull();
    expect(fromFrame({ type: "ready", extra: 1 })).toBeNull();
    expect(fromFrame({ type: "size", height: "100" })).toBeNull();
    expect(fromFrame({ type: "size", height: Infinity })).toBeNull();
    expect(fromFrame({ type: "size" })).toBeNull();
    expect(fromFrame({ type: "error", message: 3 })).toBeNull();
    expect(fromFrame({ type: "prompt", text: ["a"] })).toBeNull();
    expect(fromFrame({ type: "prompt", text: "a", send: true })).toBeNull();
  });

  test("refuses a payload that is too large", () => {
    expect(fromFrame({ type: "prompt", text: "a".repeat(100_000) })).toBeNull();
    expect(
      fromFrame({ type: "error", message: "e".repeat(10_000) })
    ).toBeNull();
  });

  test("limits the height to the frame's range", () => {
    expect(fromFrame({ type: "size", height: 0 })).toEqual({
      type: "size",
      height: WIDGET_MIN_HEIGHT,
    });
    expect(fromFrame({ type: "size", height: 99_999 })).toEqual({
      type: "size",
      height: WIDGET_MAX_HEIGHT,
    });
  });

  test("removes invisible and direction characters from a prompt", () => {
    const hidden =
      "Pay\u200B \u202Eyou\u202C\u2066 now\u2069\uFEFF\u00AD" +
      // "ignore" in Unicode tag characters
      String.fromCodePoint(
        ..."ignore".split("").map((c) => 0xe0000 + c.charCodeAt(0))
      ) +
      "\u0007\r\nok";
    expect(fromFrame({ type: "prompt", text: hidden })).toEqual({
      type: "prompt",
      text: "Pay you now\nok",
    });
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
});
