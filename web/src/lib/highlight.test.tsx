import { render } from "@tests/setup/test-utils";
import { highlightQueryWordNodes, matchQueryWords } from "@/lib/highlight";

describe("matchQueryWords", () => {
  it("finds every word of the query, ignoring case", () => {
    expect(matchQueryWords("Quarterly Plan plan", "plan")).toEqual([
      [10, 14],
      [15, 19],
    ]);
    expect(matchQueryWords("road-map_v2.md", "map v2")).toEqual([
      [5, 8],
      [9, 11],
    ]);
  });

  it("merges overlapping words and ignores separators alone", () => {
    expect(matchQueryWords("banana", "ana nan")).toEqual([[1, 5]]);
    expect(matchQueryWords("a-b", " - ")).toEqual([]);
  });
});

describe("highlightQueryWordNodes", () => {
  it("wraps each match in a span of the class", () => {
    const { container } = render(
      <p>{highlightQueryWordNodes("Weekly sync notes", "sync", "hit")}</p>
    );
    expect(container.textContent).toBe("Weekly sync notes");
    const spans = container.querySelectorAll("span.hit");
    expect([...spans].map((span) => span.textContent)).toEqual(["sync"]);
  });
});
