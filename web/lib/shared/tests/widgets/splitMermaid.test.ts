import { splitMermaid } from "@onyx-ai/shared/widgets";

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
  it("keeps the next top-level diagram after a list fence", () => {
    const list = "- ```mermaid\n  graph LR\n  ```\n";
    expect(splitMermaid(list + "```mermaid\ngraph TD\n```")).toEqual([
      { kind: "markdown", content: list },
      { kind: "mermaid", content: "graph TD" },
    ]);
  });
  it.each([
    "```mermaid\ngraph LR\n``",
    "````md\n```mermaid\ngraph LR\n```\n````",
    "- item\n  ```mermaid\n  graph LR\n  ```",
    "> ```mermaid\n> graph LR\n> ```",
    "    ```mermaid\n    graph LR\n    ```",
  ])("keeps nested and open fences in markdown: %s", (content) => {
    expect(splitMermaid(content)).toEqual([{ kind: "markdown", content }]);
  });
});
