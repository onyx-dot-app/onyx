import { unified } from "unified";
import remarkParse from "remark-parse";
import { remarkOpenMermaidFence } from "@/lib/answerText/remarkOpenMermaidFence";
import type { MarkdownAstNode } from "@/lib/answerText/remarkGithubAlerts";

const parser = unified().use(remarkParse).use(remarkOpenMermaidFence);

/** Whether each code block in `markdown` is marked open, in order. */
function openFences(markdown: string): boolean[] {
  const marks: boolean[] = [];
  const visit = (node: MarkdownAstNode) => {
    if (node.type === "code")
      marks.push(node.data?.hProperties?.dataFenceOpen === true);
    node.children?.forEach(visit);
  };
  visit(parser.runSync(parser.parse(markdown), markdown));
  return marks;
}

test.each([
  ["a closed fence", "```mermaid\ngraph TD\n```", [false]],
  ["a closed fence and a blank line", "```mermaid\ngraph TD\n```\n\n", [false]],
  ["a longer closing fence", "```mermaid\ngraph TD\n`````", [false]],
  ["a tilde fence", "~~~mermaid\ngraph TD\n~~~", [false]],
  ["an empty closed fence", "```mermaid\n```", [false]],
  ["a fence in a list item", "- Flow\n\n  ```mermaid\n  a\n  ```", [false]],
  ["a fence in a block quote", "> ```mermaid\n> a\n> ```", [false]],
  ["only the opening line", "```mermaid", [true]],
  ["a fence still streaming", "```mermaid\ngraph TD\n  A --", [true]],
  ["a fence ending in a newline", "```mermaid\ngraph TD\n", [true]],
  ["a shorter closing fence", "````mermaid\ngraph TD\n```", [true]],
  ["backticks inside a tilde fence", "~~~mermaid\n```", [true]],
  [
    "a closed fence before an open one",
    "```mermaid\na\n```\n\n```mermaid\nb",
    [false, true],
  ],
  ["other languages", "```ts\nconst x", [false]],
])("%s", (_name, markdown, expected) => {
  expect(openFences(markdown)).toEqual(expected);
});
