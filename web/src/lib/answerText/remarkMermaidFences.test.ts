import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import { remarkMermaidFences } from "@/lib/answerText/remarkMermaidFences";
import type { MarkdownAstNode } from "@/lib/answerText/remarkGithubAlerts";

const parser = unified()
  .use(remarkParse)
  .use(remarkGfm)
  .use(remarkMermaidFences);

/** The `data-mermaid` state of each code block in `markdown`, in order. */
function fenceStates(markdown: string): (string | boolean | undefined)[] {
  const states: (string | boolean | undefined)[] = [];
  const visit = (node: MarkdownAstNode) => {
    if (node.type === "code") states.push(node.data?.hProperties?.dataMermaid);
    node.children?.forEach(visit);
  };
  visit(parser.runSync(parser.parse(markdown), markdown));
  return states;
}

test.each([
  ["a closed fence", "```mermaid\ngraph TD\n```", ["closed"]],
  [
    "a closed fence and a blank line",
    "```mermaid\ngraph TD\n```\n\n",
    ["closed"],
  ],
  ["a longer closing fence", "```mermaid\ngraph TD\n`````", ["closed"]],
  [
    "a closing fence with trailing spaces",
    "```mermaid\ngraph TD\n```   ",
    ["closed"],
  ],
  ["a closing fence 3 spaces in", "```mermaid\ngraph TD\n   ```", ["closed"]],
  ["a tilde fence", "~~~mermaid\ngraph TD\n~~~", ["closed"]],
  ["an empty closed fence", "```mermaid\n```", ["closed"]],
  ["an upper-case language", "```Mermaid\ngraph TD\n```", ["closed"]],
  [
    "a language with a file name",
    "```mermaid:flow.mmd\ngraph TD\n```",
    ["closed"],
  ],
  ["a .mermaid file name", "```flow.mermaid\ngraph TD\n```", ["closed"]],
  ["a .mmd file name", "```flow.mmd\ngraph TD\n```", ["closed"]],
  ["a fence in a list item", "- Flow\n\n  ```mermaid\n  a\n  ```", ["closed"]],
  [
    "a fence in a wide list item",
    "1.  Flow\n\n    ```mermaid\n    a\n    ```",
    ["closed"],
  ],
  ["a fence in a block quote", "> ```mermaid\n> a\n> ```", ["closed"]],
  [
    "a tab-indented closer in a list item",
    "- ```mermaid\n  a\n\t```",
    ["closed"],
  ],
  [
    "a block quote in a list item",
    "- > ```mermaid\n  > a\n  > ```",
    ["closed"],
  ],
  ["a closing fence with a CRLF", "```mermaid\r\na\r\n```\r\n", ["closed"]],
  ["lines that end in a CR", "```mermaid\rgraph TD\rA-->B\r```", ["closed"]],
  ["a closed fence with one blank line", "```mermaid\n\n```", ["closed"]],
  // Its block quote ended it without a closing fence.
  ["a fence that its container ends", "> ```mermaid\n> a\n\nAfter", ["open"]],
  [
    "a quoted fence with a blank quoted line",
    "> ```mermaid\n> flowchart LR\n>   A-->B\n>\n",
    ["open"],
  ],
  [
    "a fence in a list in a block quote",
    "> - ```mermaid\n>   flowchart LR\n>   A-->B\n>\n",
    ["open"],
  ],
  ["only the opening line", "```mermaid", ["open"]],
  ["a fence still streaming", "```mermaid\ngraph TD\n  A --", ["open"]],
  ["a fence ending in a newline", "```mermaid\ngraph TD\n", ["open"]],
  ["a closing fence 4 spaces in", "```mermaid\ngraph TD\n    ```", ["open"]],
  ["a shorter closing fence", "````mermaid\ngraph TD\n```", ["open"]],
  ["backticks inside a tilde fence", "~~~mermaid\n```", ["open"]],
  [
    "a closed fence before an open one",
    "```mermaid\na\n```\n\n```mermaid\nb",
    ["closed", "open"],
  ],
  ["other languages", "```ts\nconst x", [undefined]],
])("%s", (_name, markdown, expected) => {
  expect(fenceStates(markdown)).toEqual(expected);
});

test("without the source it fails loudly", () => {
  const markdown = "```mermaid\na\n```";
  expect(() => parser.runSync(parser.parse(markdown))).toThrow(
    "remarkMermaidFences needs the markdown source"
  );
});
