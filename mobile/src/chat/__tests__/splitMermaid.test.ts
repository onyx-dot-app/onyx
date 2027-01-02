import { describe, expect, it, test } from "@jest/globals";
import { splitMermaid, mermaidBlocks } from "@/chat/splitMermaid";

describe("splitMermaid", () => {
  it("extracts closed fences including one at the stream boundary", () => {
    expect(
      splitMermaid(
        "Intro\n```mermaid\ngraph TD\n```\nNext\n~~~mermaid\r\nsequenceDiagram\r\n~~~~",
      ),
    ).toEqual([
      { kind: "markdown", content: "Intro\n" },
      { kind: "mermaid", content: "graph TD" },
      { kind: "markdown", content: "Next\n" },
      { kind: "mermaid", content: "sequenceDiagram" },
    ]);
  });
  it.each([
    'mermaid title="flow.mmd"',
    "Mermaid:flow.mmd",
    "flow.mmd",
    "flow.mermaid",
  ])("recognizes the web fence heading %s", (heading) => {
    expect(splitMermaid("~~~" + heading + "\ngraph TD\n~~~")).toEqual([
      { kind: "mermaid", content: "graph TD" },
    ]);
  });
  it.each([
    ["- item", " "],
    ["12. item", "   "],
  ])("allows a top-level fence less indented than %s", (item, indent) => {
    const list = item + "\n\n";
    expect(
      splitMermaid(list + indent + "~~~mermaid\ngraph TD\n" + indent + "~~~"),
    ).toEqual([
      { kind: "markdown", content: list },
      { kind: "mermaid", content: "graph TD" },
    ]);
  });
  it.each([
    "- ```mermaid\n  graph LR\n  ```\n",
    "- ```mermaid\n  graph LR\n\n",
  ])("keeps the next top-level diagram after a list fence: %s", (list) => {
    expect(splitMermaid(list + "```mermaid\ngraph TD\n```")).toEqual([
      { kind: "markdown", content: list },
      { kind: "mermaid", content: "graph TD" },
    ]);
  });
  it.each([
    "```mermaid\ngraph LR\n``",
    "````md\n```mermaid\ngraph LR\n```\n````",
    "- item\n  ```mermaid\n  graph LR\n  ```",
    "~~~ts title=flow.mmd\ngraph TD\n~~~",
    "1. item\n\n   ~~~mermaid\n   graph TD\n   ~~~",
    "> ```mermaid\n> graph LR\n> ```",
    "    ```mermaid\n    graph LR\n    ```",
  ])("keeps nested and open fences in markdown: %s", (content) => {
    expect(splitMermaid(content)).toEqual([{ kind: "markdown", content }]);
  });
});

test("an unknown file extension cannot resolve an inherited property", () => {
  const text = "~~~file.constructor\ntext\n~~~\nmermaid";
  expect(splitMermaid(text)).toEqual([{ kind: "markdown", content: text }]);
});

it.each(["* * *", "- - -", " *  *   *"])(
  "does not start a list at the thematic break %s",
  (rule) => {
    const start = rule + "\n\n";
    expect(splitMermaid(start + "  ~~~mermaid\n  graph TD\n  ~~~")).toEqual([
      { kind: "markdown", content: start },
      { kind: "mermaid", content: "graph TD" },
    ]);
  },
);
it.each(["-     item", "1.     item"])(
  "keeps a fence under a list item with indented code: %s",
  (item) => {
    const indent = item.startsWith("1.") ? "   " : "  ";
    const text =
      item +
      "\n\n" +
      indent +
      "~~~mermaid\n" +
      indent +
      "graph TD\n" +
      indent +
      "~~~";
    expect(splitMermaid(text)).toEqual([{ kind: "markdown", content: text }]);
  },
);

it.each(["Title\n-\n", "-\n\n", "-     \n\n", "1.\n\n"])(
  "extracts a diagram after a heading or a closed empty list %s",
  (prefix) => {
    expect(splitMermaid(prefix + "  ~~~mermaid\n  graph TD\n  ~~~")).toEqual([
      { kind: "markdown", content: prefix },
      { kind: "mermaid", content: "graph TD" },
    ]);
  },
);
it.each(["-", "-     ", "*"])(
  "keeps an immediate continuation of an empty item %s",
  (marker) => {
    const content = marker + "\n  ~~~mermaid\n  graph TD\n  ~~~";
    expect(splitMermaid(content)).toEqual([{ kind: "markdown", content }]);
  },
);

test("reveals a diagram only after the typewriter reaches the closing fence", () => {
  const text = "~~~mermaid\ngraph TD\n~~~\nAfter";
  const blocks = mermaidBlocks(text);
  const partial = text.slice(0, text.indexOf("After") - 2);
  expect(splitMermaid(partial, blocks)).toEqual([
    { kind: "markdown", content: partial },
  ]);
  expect(splitMermaid(text, blocks)).toEqual([
    { kind: "mermaid", content: "graph TD" },
    { kind: "markdown", content: "After" },
  ]);
});

it.each([
  ["~~~", "", "\n"],
  ["~~~~", "~~ \t", "\r\n"],
])(
  "keeps the diagram mounted as the closing line grows after %s",
  (marker, suffix, newline) => {
    const shown =
      marker + "mermaid" + newline + "graph TD" + newline + "  " + marker;
    const next = shown + suffix + newline + "After";
    const blocks = mermaidBlocks(next);
    const partial = shown.slice(0, -1);
    expect(splitMermaid(partial, blocks)).toEqual([
      { kind: "markdown", content: partial },
    ]);
    const diagram = { kind: "mermaid", content: "graph TD" };
    expect(splitMermaid(shown)).toEqual([diagram]);
    for (let end = shown.length; end <= next.indexOf("After"); end++) {
      expect(splitMermaid(next.slice(0, end), blocks)).toEqual([diagram]);
    }
    expect(splitMermaid(next, blocks)).toEqual([
      diagram,
      { kind: "markdown", content: "After" },
    ]);
  },
);

it.each([true, false])(
  "keeps references across a diagram with definition first %s",
  (first) => {
    const definition = "[guide]: https://example.com/guide";
    const link = "Read [the guide][Guide].";
    const diagram = "\n~~~mermaid\ngraph TD\n~~~\n";
    const text = first
      ? definition + diagram + link
      : link + diagram + definition;
    const parts = splitMermaid(text);
    const paragraph = parts.find((part) => part.content.includes(link));
    expect(paragraph?.content).toContain(definition);
    expect(paragraph?.content).toContain(link);
  },
);

test("shares only definitions from Markdown and preserves first definition priority", () => {
  const text =
    "> [guide]:\n>   https://first.example\n\n~~~mermaid\n[other]: https://ignored.example\n~~~\n[guide]: https://second.example\n\n![guide][] and [other]";
  const last = splitMermaid(text).at(-1)?.content;
  expect(last).toMatch(/^\[guide\]: https:\/\/first\.example/);
  expect(last).not.toContain("ignored.example");
});
