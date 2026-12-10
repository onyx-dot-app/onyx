import {
  flatFields,
  isEcho,
  isEmptyPayload,
  omittedMedia,
  toolOutput,
} from "@/lib/timeline/chat/toolPayload";
import type { JsonValue } from "@/lib/json";

describe("flatFields", () => {
  test("lists a flat object", () => {
    expect(flatFields({ repo: "onyx", limit: 3, draft: false })).toEqual([
      ["repo", "onyx"],
      ["limit", 3],
      ["draft", false],
    ]);
  });

  test.each<[string, JsonValue | undefined]>([
    ["nested", { options: { max: 2 } }],
    ["array value", { fields: ["a"] }],
    ["array", [1, 2]],
    ["multiline", { text: "a\nb" }],
    ["long", { text: "x".repeat(121) }],
    ["long key", { ["x".repeat(121)]: 1 }],
    ["multiline key", { "a\nb": 1 }],
    ["empty", {}],
    ["text", "hello"],
    ["null", null],
  ])("returns null for %s", (_, payload) => {
    expect(flatFields(payload)).toBeNull();
  });
});

describe("isEmptyPayload", () => {
  test.each<[JsonValue | undefined, boolean]>([
    [null, true],
    [undefined, true],
    ["  ", true],
    [{}, true],
    [[], true],
    ["ok", false],
    [0, false],
    [{ a: 1 }, false],
  ])("%j -> %s", (payload, empty) => {
    expect(isEmptyPayload(payload)).toBe(empty);
  });
});

describe("isEcho", () => {
  test("a response with the request's own fields repeats it", () => {
    expect(isEcho([["name", "pptx"]], [["name", "pptx"]])).toBe(true);
  });

  test("the same value under another key is a real answer", () => {
    expect(isEcho([["count", "3"]], [["limit", "3"]])).toBe(false);
    expect(isEcho([["status", "open"]], [["state", "open"]])).toBe(false);
  });

  test("preserves value types and cannot conflate a key with its value", () => {
    expect(isEcho(flatFields({ count: "3" }), flatFields({ count: 3 }))).toBe(
      false
    );
    expect(
      isEcho(flatFields({ a: "b\u0000c" }), flatFields({ "a\u0000b": "c" }))
    ).toBe(false);
  });

  test("a payload that is not flat fields is never an echo", () => {
    expect(isEcho(null, [["name", "pptx"]])).toBe(false);
  });
});

describe("toolOutput", () => {
  test("takes the output out of its one-key envelope", () => {
    expect(toolOutput({ tool_result: [1, 2] }, false)).toEqual([1, 2]);
    expect(toolOutput({ error: "locked" }, true)).toBe("locked");
    expect(toolOutput({ structured_content: { open: 2 } }, false)).toEqual({
      open: 2,
    });
  });

  test("shows a structured null or blank string as its JSON", () => {
    expect(toolOutput({ structured_content: null }, false)).toBe("null");
    expect(toolOutput({ structured_content: "" }, false)).toBe('""');
    // No structured content and no text stays empty.
    expect(toolOutput({ tool_result: "" }, false)).toBe("");
  });

  test("leaves out the media notes of saved files", () => {
    const media = ["image image/png saved as the file 'chart.png'"];
    expect(
      toolOutput({ tool_result: "Here is the chart.", media }, false)
    ).toBe("Here is the chart.");
    expect(
      toolOutput({ structured_content: { open: 2 }, media }, false)
    ).toEqual({ open: 2 });
    expect(
      toolOutput(
        { structured_content: { open: 2 }, text: "2 open", media },
        false
      )
    ).toEqual({ structured_content: { open: 2 }, text: "2 open" });
  });

  test("takes a failed call's result out of its error", () => {
    const media = ["image image/png saved as the file 'shot.png'"];
    expect(
      toolOutput({ error: { tool_result: "Timed out.", media } }, true)
    ).toBe("Timed out.");
    expect(
      toolOutput(
        { error: { structured_content: { code: 7 }, text: "no" } },
        true
      )
    ).toEqual({ structured_content: { code: 7 }, text: "no" });
  });

  test("keeps any other payload", () => {
    expect(toolOutput({ tool_result: 1, count: 2 }, false)).toEqual({
      tool_result: 1,
      count: 2,
    });
    expect(toolOutput({ error: "x" }, false)).toEqual({ error: "x" });
    expect(toolOutput({ tool_result: 1 }, true)).toEqual({ tool_result: 1 });
    expect(
      toolOutput({ structured_content: { open: 2 }, text: "2 open" }, false)
    ).toEqual({ structured_content: { open: 2 }, text: "2 open" });
    expect(toolOutput("text", false)).toBe("text");
    expect(toolOutput(undefined, false)).toBeUndefined();
  });
});

describe("omittedMedia", () => {
  const saved = "image image/png saved as the file 'chart.png'";
  const omitted = "image image/png omitted: larger than the file limit";

  test("keeps only the notes of media that the backend did not save", () => {
    expect(
      omittedMedia({ tool_result: "x", media: [saved, omitted] }, false)
    ).toEqual([omitted]);
    expect(
      omittedMedia({ error: { tool_result: "x", media: [omitted] } }, true)
    ).toEqual([omitted]);
  });

  test("returns no notes for a payload without media", () => {
    expect(omittedMedia({ tool_result: "x" }, false)).toEqual([]);
    expect(omittedMedia({ error: "x" }, true)).toEqual([]);
    expect(omittedMedia("x", false)).toEqual([]);
  });
});
