import { changeExcerpts } from "@/lib/library/changeExcerpt";

const lines = (count: number, prefix = "line") =>
  Array.from({ length: count }, (_, i) => `${prefix} ${i + 1}`);

describe("changeExcerpts", () => {
  it("cuts before and after an appended section so that it shows", () => {
    const before = lines(10).join("\n");
    const after = [...lines(10), "## New", "added"].join("\n");

    expect(changeExcerpts(before, after)).toEqual({
      before: "…\nline 10",
      after: "…\nline 10\n## New\nadded",
    });
  });

  it("keeps one line of context around a change in the middle", () => {
    const before = lines(10).join("\n");
    const after = lines(10)
      .map((line) => (line === "line 5" ? "line five" : line))
      .join("\n");

    expect(changeExcerpts(before, after)).toEqual({
      before: "…\nline 4\nline 5\nline 6\n…",
      after: "…\nline 4\nline five\nline 6\n…",
    });
  });

  it("cuts a long line around the first character that differs", () => {
    const head = "x".repeat(300);
    const { before, after } = changeExcerpts(`${head} old`, `${head} new`);

    expect(after?.startsWith("…")).toBe(true);
    expect(after).toContain("new");
    expect(before).toContain("old");
  });

  it("shows an added or removed text from its start", () => {
    expect(changeExcerpts(null, "a\nb")).toEqual({
      before: null,
      after: "a\nb",
    });
    expect(changeExcerpts(lines(9).join("\n"), null)).toEqual({
      before: [...lines(6), "…"].join("\n"),
      after: null,
    });
  });

  it("shows the start of a long line that is the same", () => {
    const line = `start ${"x".repeat(400)}`;
    expect(changeExcerpts(line, line).after).toMatch(/^start x/);
  });

  it("shows the start of texts that are the same", () => {
    expect(changeExcerpts("a\nb", "a\nb")).toEqual({
      before: "a\nb",
      after: "a\nb",
    });
  });
});
