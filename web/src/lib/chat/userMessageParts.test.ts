import { quoteRanges, userMessageParts } from "@/lib/chat/userMessageParts";

function inline(
  text: string,
  mentions: { type: "skill"; name: string }[] = []
) {
  const [part] = userMessageParts(text, mentions);
  if (!part || part.kind !== "text") throw new Error("expected a text part");
  return part.inline;
}

describe("userMessageParts", () => {
  it("keeps plain text as one run", () => {
    expect(inline("snake_case and 2 * 3")).toEqual([
      { text: "snake_case and 2 * 3", marks: "" },
    ]);
  });

  it("styles marked text and drops its delimiters", () => {
    expect(inline("a **b** `c`")).toEqual([
      { text: "a ", marks: "" },
      { text: "b", marks: "bold" },
      { text: " ", marks: "" },
      { text: "c", marks: "code" },
    ]);
  });

  it("gives a link label and a bare URL their target", () => {
    expect(inline("[docs](https://x.y/a) https://z.w")).toEqual([
      { text: "docs", marks: "link", href: "https://x.y/a" },
      { text: " ", marks: "" },
      { text: "https://z.w", marks: "link", href: "https://z.w" },
    ]);
  });

  it("hides the target of a link whose label is a URL", () => {
    expect(inline("[https://example.com](https://target.com)")).toEqual([
      {
        text: "https://example.com",
        marks: "link",
        href: "https://target.com",
      },
    ]);
  });

  it("keeps the own target of a URL in an escaped label", () => {
    expect(inline("\\[see https://good.test now](https://other.test)")).toEqual(
      [
        { text: "[see ", marks: "" },
        { text: "https://good.test", marks: "link", href: "https://good.test" },
        { text: " now](", marks: "" },
        {
          text: "https://other.test",
          marks: "link",
          href: "https://other.test",
        },
        { text: ")", marks: "" },
      ]
    );
  });

  it("does not link a target that is not http(s)", () => {
    expect(inline("[x](javascript:alert)")).toEqual([
      { text: "x", marks: "link" },
    ]);
  });

  it("starts a heading without the space after its hashes", () => {
    expect(inline("## Title")).toEqual([{ text: "Title", marks: "h2" }]);
  });

  it("groups the quoted lines that follow each other", () => {
    const runs = inline("intro\n> a **b**\n> c\n\nafter\n> d");
    expect(
      quoteRanges(runs).map(([start, end]) =>
        runs
          .slice(start, end)
          .map((run) => ("marks" in run ? run.text : run.name))
          .join("")
      )
    ).toEqual(["a b\nc", "d"]);
  });

  it("keeps a task box as text", () => {
    expect(inline("- [x] done")).toContainEqual({
      text: "[x]",
      marks: "task done",
    });
  });

  it("carries a mark across a mention chip", () => {
    const runs = inline("**use /lint now**", [{ type: "skill", name: "lint" }]);
    expect(runs.map((run) => ("marks" in run ? run.marks : run.name))).toEqual([
      "bold",
      "lint",
      "bold",
    ]);
  });
});
