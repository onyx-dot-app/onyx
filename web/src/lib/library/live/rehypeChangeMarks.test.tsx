/**
 * The Markdown viewer with the change marks: which rendered blocks a range
 * of source lines marks, where a marker of removed text goes, that no
 * block moves, and that the code blocks keep their state.
 */
import { render } from "@tests/setup/test-utils";
import type { LineMarks, MarkedLines } from "@/lib/library/live/highlight";
import {
  CHANGE_ATTRIBUTE,
  rehypeChangeMarks,
} from "@/lib/library/live/rehypeChangeMarks";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";

jest.mock("@/lib/timeline/components/bodies/CodeBlockBody", () => ({
  CodeBlockBody: ({ code }: { code: string }) => <pre>{code}</pre>,
}));

const LABELS = { added: "Added", changed: "Changed", removed: "Removed here" };
const NO_MARKS: LineMarks = { lines: [], removedBefore: [] };

// Line numbers at the left of each line; the first line is 1.
const SAMPLE = [
  /*  1 */ "# Plan",
  /*  2 */ "",
  /*  3 */ "Intro paragraph",
  /*  4 */ "that spans two lines.",
  /*  5 */ "",
  /*  6 */ "## Steps",
  /*  7 */ "",
  /*  8 */ "- one",
  /*  9 */ "- two",
  /* 10 */ "- three",
  /* 11 */ "",
  /* 12 */ "| A | B |",
  /* 13 */ "| - | - |",
  /* 14 */ "| 1 | 2 |",
  /* 15 */ "| 3 | 4 |",
  /* 16 */ "",
  /* 17 */ "```js",
  /* 18 */ "const x = 1;",
  /* 19 */ "```",
  /* 20 */ "",
  /* 21 */ "Last paragraph.",
  /* 22 */ "",
];

function changed(first: number, last = first): MarkedLines {
  return { kind: "changed", first, last };
}

function preview(marks: LineMarks | null, text: string) {
  return (
    <MarkdownFilePreview
      text={text}
      variant="page"
      rehypePlugins={
        marks ? [[rehypeChangeMarks, { marks, labels: LABELS }]] : undefined
      }
    />
  );
}

function documentOf(container: HTMLElement): Element {
  const root = container.querySelector(".prose");
  if (!root) throw new Error("no document");
  return root;
}

function renderMarked(marks: LineMarks, text = SAMPLE.join("\n")) {
  return documentOf(render(preview(marks, text)).container);
}

/** Each marked block as "<tag> <kind>: <text>". */
function marked(root: Element): string[] {
  return Array.from(
    root.querySelectorAll(
      `[${CHANGE_ATTRIBUTE}]:not([${CHANGE_ATTRIBUTE}="removed"])`
    )
  ).map(
    (node) =>
      `${node.tagName.toLowerCase()} ${node.getAttribute(CHANGE_ATTRIBUTE)}: ${node.textContent?.replace(/\s+/g, " ").trim()}`
  );
}

/** The top-level elements: "removed" for a marker, "sr:<text>" for a label. */
function outline(root: Element): string[] {
  return Array.from(root.children).map((node) => {
    if (node.getAttribute(CHANGE_ATTRIBUTE) === "removed") return "removed";
    if (node.classList.contains("sr-only")) return `sr:${node.textContent}`;
    return node.tagName.toLowerCase();
  });
}

/** The top-level element with this tag that is not an added one. */
function block(root: Element, tagName: string): Element {
  const found = Array.from(root.children).find(
    (node) => node.tagName.toLowerCase() === tagName
  );
  if (!found) throw new Error(`no ${tagName}`);
  return found;
}

describe("rehypeChangeMarks", () => {
  it.each<[string, MarkedLines, string[]]>([
    ["the first block", changed(1), ["h1 changed: Plan"]],
    [
      "a block that spans lines, from its second line",
      changed(4),
      ["p changed: Intro paragraph that spans two lines."],
    ],
    ["a heading", changed(6), ["h2 changed: Steps"]],
    ["a whole list for one item", changed(9), ["ul changed: one two three"]],
    ["a whole table for one row", changed(14), ["table changed: AB1234"]],
    ["a code block", changed(18), ["div changed: const x = 1;"]],
    ["the last block", changed(21), ["p changed: Last paragraph."]],
    ["an empty line", changed(11), []],
    [
      "a range over several blocks",
      { kind: "added", first: 9, last: 13 },
      ["ul added: one two three", "table added: AB1234"],
    ],
  ])("marks %s", (_, range, expected) => {
    expect(marked(renderMarked({ lines: [range], removedBefore: [] }))).toEqual(
      expected
    );
  });

  it("marks a block that an added and a changed range touch as changed", () => {
    const root = renderMarked({
      lines: [changed(4), { kind: "added", first: 3, last: 3 }],
      removedBefore: [],
    });
    expect(marked(root)).toEqual([
      "p changed: Intro paragraph that spans two lines.",
    ]);
  });

  it("puts a label for a screen reader before each marked block", () => {
    const root = renderMarked({
      lines: [changed(3), { kind: "added", first: 21, last: 21 }],
      removedBefore: [],
    });
    expect(outline(root)).toEqual([
      "h1",
      "sr:Changed",
      "p",
      "h2",
      "ul",
      "table",
      "div",
      "sr:Added",
      "p",
    ]);
  });

  it("reads lines with CRLF breaks as the server counts them", () => {
    const root = renderMarked(
      { lines: [changed(9), changed(21)], removedBefore: [] },
      SAMPLE.join("\r\n")
    );
    expect(marked(root)).toEqual([
      "ul changed: one two three",
      "p changed: Last paragraph.",
    ]);
  });

  it("puts a marker before the first block", () => {
    const root = renderMarked({ lines: [], removedBefore: [1] });
    expect(outline(root).slice(0, 2)).toEqual(["removed", "h1"]);
  });

  it("puts a marker between two blocks", () => {
    const root = renderMarked({ lines: [], removedBefore: [5] });
    expect(outline(root)).toEqual([
      "h1",
      "p",
      "removed",
      "h2",
      "ul",
      "table",
      "div",
      "p",
    ]);
  });

  it("puts a marker for a place inside a list before the whole list", () => {
    const root = renderMarked({ lines: [], removedBefore: [9] });
    expect(outline(root).slice(2, 5)).toEqual(["h2", "removed", "ul"]);
  });

  it("puts a marker after the last block", () => {
    const root = renderMarked({ lines: [], removedBefore: [22] });
    expect(outline(root).slice(-2)).toEqual(["p", "removed"]);
  });

  it("puts a marker after the last block, before the footnotes", () => {
    const root = renderMarked(
      { lines: [], removedBefore: [4] },
      "Text[^1]\n\n[^1]: A note\n"
    );
    expect(outline(root)).toEqual(["p", "removed", "section"]);
  });

  it("gives a marked block a colored bar at its start edge", () => {
    const root = renderMarked({
      lines: [changed(3), { kind: "added", first: 21, last: 21 }],
      removedBefore: [],
    });
    const intro = root.querySelector(`p[${CHANGE_ATTRIBUTE}="changed"]`);
    const last = root.querySelector(`p[${CHANGE_ATTRIBUTE}="added"]`);
    expect(intro).toHaveClass(
      "relative",
      "before:absolute",
      "before:-start-3",
      "before:bg-status-info-05"
    );
    expect(last).toHaveClass("before:bg-status-success-05");
  });

  it("gives a marker a label for a screen reader and hides its line", () => {
    const root = renderMarked({ lines: [], removedBefore: [5, 5] });
    const markers = root.querySelectorAll(`[${CHANGE_ATTRIBUTE}="removed"]`);
    expect(markers).toHaveLength(1);
    const [line, label] = Array.from(markers[0]?.children ?? []);
    expect(line).toHaveAttribute("aria-hidden", "true");
    expect(label).toHaveClass("sr-only");
    expect(label).toHaveTextContent("Removed here");
  });

  it("marks at most 200 blocks", () => {
    const text = Array.from({ length: 300 }, (_, index) => `Para ${index}`);
    const root = renderMarked(
      { lines: [changed(1, 600)], removedBefore: [] },
      text.join("\n\n")
    );
    expect(marked(root)).toHaveLength(200);
  });

  describe("margins", () => {
    it.each(["## H", "### H", "#### H", "---"])(
      "gives the block after %s and an added element its zero top margin",
      (first) => {
        const text = `Before\n\n${first}\n\nText\n\nMore\n`;
        const removed = renderMarked({ lines: [], removedBefore: [5] }, text);
        expect(
          removed.querySelector(`[${CHANGE_ATTRIBUTE}="removed"] + p`)
        ).toHaveClass("mt-0!");

        const labelled = renderMarked(
          { lines: [changed(5)], removedBefore: [] },
          text
        );
        expect(labelled.querySelector(`p[${CHANGE_ATTRIBUTE}]`)).toHaveClass(
          "mt-0!"
        );
      }
    );

    it("keeps the margin of a block after an added element and a paragraph", () => {
      const root = renderMarked(
        { lines: [changed(3)], removedBefore: [3] },
        "One\n\nTwo\n"
      );
      expect(outline(root)).toEqual(["p", "removed", "sr:Changed", "p"]);
      expect(root.children[3]).not.toHaveClass("mt-0!");
    });

    it("gives the first block its zero top margin after an added element", () => {
      const marker = renderMarked({ lines: [], removedBefore: [1] });
      expect(block(marker, "h1")).toHaveClass("mt-0!");
      const label = renderMarked({ lines: [changed(1)], removedBefore: [] });
      expect(block(label, "h1")).toHaveClass("mt-0!");
    });

    it("gives the last block its zero bottom margin before a marker", () => {
      const root = renderMarked({ lines: [], removedBefore: [22] });
      expect(root.children[root.children.length - 2]).toHaveClass("mb-0!");
    });

    it("adds no margin class with no added element", () => {
      const root = renderMarked({ lines: [], removedBefore: [] });
      expect(root.querySelector("[class*=mt-0], [class*=mb-0]")).toBeNull();
    });
  });

  it("keeps each code block mounted when the marks go", () => {
    const text = [
      "Intro",
      "",
      "```",
      "first",
      "```",
      "",
      "```",
      "second",
      "```",
      "",
    ].join("\n");
    const { container, rerender } = render(
      preview({ lines: [changed(4)], removedBefore: [3] }, text)
    );
    const codeBlocks = () =>
      Array.from(
        documentOf(container).querySelectorAll(
          '[data-testid="answer-code-block"]'
        )
      );
    const [first, second] = codeBlocks();
    expect(first).toHaveAttribute(CHANGE_ATTRIBUTE, "changed");

    rerender(preview(null, text));
    expect(codeBlocks()[0]).toBe(first);
    expect(codeBlocks()[1]).toBe(second);
    expect(first).not.toHaveAttribute(CHANGE_ATTRIBUTE);
  });

  it("gives the same document as no plug-in when nothing is marked", () => {
    const text = SAMPLE.join("\n");
    const plain = render(preview(null, text)).container.innerHTML;
    expect(render(preview(NO_MARKS, text)).container.innerHTML).toBe(plain);
  });
});
