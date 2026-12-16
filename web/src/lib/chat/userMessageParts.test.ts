import { userMessageParts } from "@/lib/chat/userMessageParts";

function inline(
  text: string,
  mentions: { type: "skill"; name: string; index?: number }[] = []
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

  it("keeps a closing parenthesis that the URL opened", () => {
    expect(inline("(https://x.com/Foo_(bar)).")).toContainEqual({
      text: "https://x.com/Foo_(bar)",
      marks: "link",
      href: "https://x.com/Foo_(bar)",
    });
  });

  it("reads a mention in a link target as its text, and does not show it", () => {
    expect(
      inline("[x](https://a.test/review)", [
        { type: "skill", name: "review", index: 18 },
      ])
    ).toEqual([{ text: "x", marks: "link", href: "https://a.test/review" }]);
  });

  it("keeps a bracket pair and its target in a bare URL", () => {
    expect(inline("https://example.com/?q=[x](y)/z")).toEqual([
      {
        text: "https://example.com/?q=[x](y)/z",
        marks: "link",
        href: "https://example.com/?q=[x](y)/z",
      },
    ]);
  });

  it("ends a bare URL at the end of an escaped label", () => {
    expect(inline("\\[https://a.test](https://b.test)")).toEqual([
      { text: "[", marks: "" },
      { text: "https://a.test", marks: "link", href: "https://a.test" },
      { text: "](", marks: "" },
      { text: "https://b.test", marks: "link", href: "https://b.test" },
      { text: ")", marks: "" },
    ]);
  });

  it("gives each part of a URL around a mention the whole URL", () => {
    const runs = inline("https://a.test/review/more", [
      { type: "skill", name: "review", index: 14 },
    ]);
    expect(runs.map((run) => ("marks" in run ? run.href : run.name))).toEqual([
      "https://a.test/review/more",
      "review",
      "https://a.test/review/more",
    ]);
  });

  it("does not link a target that is not http(s)", () => {
    expect(inline("[x](javascript:alert)")).toEqual([
      { text: "x", marks: "link" },
    ]);
  });

  it("starts a heading without the space after its hashes", () => {
    expect(inline("## Title")).toEqual([{ text: "Title", marks: "h2" }]);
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
