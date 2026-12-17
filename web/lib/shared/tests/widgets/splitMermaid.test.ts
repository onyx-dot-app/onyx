import { splitMermaid } from "@onyx-ai/shared/utils";

describe("splitMermaid", () => {
  it("extracts closed fences including one at the stream boundary", () => {
    expect(
      splitMermaid(
        "Intro\n```mermaid\ngraph TD\n```\nNext\n~~~mermaid\r\nsequenceDiagram\r\n~~~~"
      )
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
      splitMermaid(list + indent + "~~~mermaid\ngraph TD\n" + indent + "~~~")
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
      { kind: "mermaid", content: "  graph TD" },
    ]);
  }
);
it.each(["-     item", "1.     item", "-     ", "-"])(
  "keeps a fence under a list item with indented code or no content: %s",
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
  }
);
