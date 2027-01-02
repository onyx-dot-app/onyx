import { describe, expect, it, test } from "@jest/globals";
import { splitFences, fenceBlocks } from "@/chat/splitFences";

describe("splitFences", () => {
  it("extracts closed fences including one at the stream boundary", () => {
    expect(
      splitFences(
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
    expect(splitFences("~~~" + heading + "\ngraph TD\n~~~")).toEqual([
      { kind: "mermaid", content: "graph TD" },
    ]);
  });
  it.each([
    ["- item", " "],
    ["12. item", "   "],
  ])("allows a top-level fence less indented than %s", (item, indent) => {
    const list = item + "\n\n";
    expect(
      splitFences(list + indent + "~~~mermaid\ngraph TD\n" + indent + "~~~"),
    ).toEqual([
      { kind: "markdown", content: list },
      { kind: "mermaid", content: "graph TD" },
    ]);
  });
  it.each([
    "- ```mermaid\n  graph LR\n  ```\n",
    "- ```mermaid\n  graph LR\n\n",
  ])("keeps the next top-level diagram after a list fence: %s", (list) => {
    expect(splitFences(list + "```mermaid\ngraph TD\n```")).toEqual([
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
    expect(splitFences(content)).toEqual([{ kind: "markdown", content }]);
  });
});

test("an unknown file extension cannot resolve an inherited property", () => {
  const text = "~~~file.constructor\ntext\n~~~\nmermaid";
  expect(splitFences(text)).toEqual([{ kind: "markdown", content: text }]);
});

it.each(["* * *", "- - -", " *  *   *"])(
  "does not start a list at the thematic break %s",
  (rule) => {
    const start = rule + "\n\n";
    expect(splitFences(start + "  ~~~mermaid\n  graph TD\n  ~~~")).toEqual([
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
    expect(splitFences(text)).toEqual([{ kind: "markdown", content: text }]);
  },
);

it.each(["Title\n-\n", "-\n\n", "-     \n\n", "1.\n\n"])(
  "extracts a diagram after a heading or a closed empty list %s",
  (prefix) => {
    expect(splitFences(prefix + "  ~~~mermaid\n  graph TD\n  ~~~")).toEqual([
      { kind: "markdown", content: prefix },
      { kind: "mermaid", content: "graph TD" },
    ]);
  },
);
it.each(["-", "-     ", "*"])(
  "keeps an immediate continuation of an empty item %s",
  (marker) => {
    const content = marker + "\n  ~~~mermaid\n  graph TD\n  ~~~";
    expect(splitFences(content)).toEqual([{ kind: "markdown", content }]);
  },
);

test("reveals a diagram only after the typewriter reaches the closing fence", () => {
  const text = "~~~mermaid\ngraph TD\n~~~\nAfter";
  const blocks = fenceBlocks(text);
  const partial = text.slice(0, text.indexOf("After") - 2);
  expect(splitFences(partial, blocks)).toEqual([
    { kind: "markdown", content: partial },
  ]);
  expect(splitFences(text, blocks)).toEqual([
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
    const blocks = fenceBlocks(next);
    const partial = shown.slice(0, -1);
    expect(splitFences(partial, blocks)).toEqual([
      { kind: "markdown", content: partial },
    ]);
    const diagram = { kind: "mermaid", content: "graph TD" };
    expect(splitFences(shown)).toEqual([diagram]);
    for (let end = shown.length; end <= next.indexOf("After"); end++) {
      expect(splitFences(next.slice(0, end), blocks)).toEqual([diagram]);
    }
    expect(splitFences(next, blocks)).toEqual([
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
    const parts = splitFences(text);
    const paragraph = parts.find((part) => part.content.includes(link));
    expect(paragraph?.content).toContain(definition);
    expect(paragraph?.content).toContain(link);
  },
);

test("shares only definitions from Markdown and preserves first definition priority", () => {
  const text =
    "> [guide]:\n>   https://first.example\n\n~~~mermaid\n[other]: https://ignored.example\n~~~\n[guide]: https://second.example\n\n![guide][] and [other]";
  const last = splitFences(text).at(-1)?.content;
  expect(last).toMatch(/^\[guide\]: https:\/\/first\.example/);
  expect(last).not.toContain("ignored.example");
});

describe("answer cards", () => {
  const card =
    '```dil\n<card title="Loan"><metric label="Rate" value={5}/></card>\n```';
  it("extracts a closed dil fence as a card", () => {
    expect(splitFences("Intro\n" + card + "\nAfter")).toEqual([
      { kind: "markdown", content: "Intro\n" },
      {
        kind: "dil",
        content: '<card title="Loan"><metric label="Rate" value={5}/></card>',
      },
      { kind: "markdown", content: "After" },
    ]);
  });
  it("shows an open fence as a pending card only while the answer streams", () => {
    const text = "Intro\n```dil\n<card title=";
    expect(splitFences(text, fenceBlocks(text), true)).toEqual([
      { kind: "markdown", content: "Intro\n" },
      { kind: "dil", content: "", pending: true },
    ]);
    expect(splitFences(text, fenceBlocks(text), false)).toEqual([
      { kind: "markdown", content: text },
    ]);
  });
  it("keeps a closed card pending until the typewriter reaches its closing fence", () => {
    const text = "Intro\n" + card + "\nAfter";
    const blocks = fenceBlocks(text);
    const shown = text.slice(0, text.indexOf("</card>"));
    expect(splitFences(shown, blocks)).toEqual([
      { kind: "markdown", content: "Intro\n" },
      { kind: "dil", content: "", pending: true },
    ]);
    expect(splitFences("Int", blocks)).toEqual([
      { kind: "markdown", content: "Int" },
    ]);
  });
  it("keeps a card nested in a list as Markdown", () => {
    const text = "- item\n  ```dil\n  <card/>\n  ```";
    expect(splitFences(text, fenceBlocks(text), true)).toEqual([
      { kind: "markdown", content: text },
    ]);
  });
});
