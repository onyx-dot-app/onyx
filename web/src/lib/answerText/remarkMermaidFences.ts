import type { Properties } from "hast";
import type { MarkdownAstNode } from "@/lib/answerText/remarkGithubAlerts";
import { parseCodeFence } from "@/lib/answerText/codeFence";

/**
 * How the answer shows a Mermaid fence: `closed` as a diagram, `open` as
 * code until its closing fence arrives.
 */
export type MermaidFenceState = "open" | "closed";

type CodeNode = MarkdownAstNode & {
  lang?: string | null;
  meta?: string | null;
  position?: {
    start: { line: number };
    end: { line: number; column: number };
  };
};

/** The `data-mermaid` state that `remarkMermaidFences` set, if any. */
export function readMermaidFenceState(
  value: Properties[string]
): MermaidFenceState | undefined {
  return value === "open" || value === "closed" ? value : undefined;
}

/**
 * Marks each Mermaid fence with `data-mermaid`: its language, read as for
 * any code block (` ```mermaid `, ` ```Mermaid `, ` ```mermaid:flow.mmd `,
 * ` ```flow.mermaid `), and whether a closing fence ended it. Every reader of
 * a fence (rendering, find in chat) takes the state from here.
 */
export function remarkMermaidFences() {
  return (tree: MarkdownAstNode) => {
    const visit = (node: CodeNode) => {
      node.children?.forEach(visit);
      if (
        node.type !== "code" ||
        !node.position ||
        parseCodeFence(
          node.lang ?? undefined,
          node.meta ?? undefined
        ).language?.toLowerCase() !== "mermaid"
      )
        return;
      const { start, end } = node.position;
      const contentLines = node.value
        ? node.value.split(/\r\n|\r|\n/).length
        : 0;
      // Remark leaves the closing fence out of the value: a closed fence
      // spans its opening line, its content and a closing line with text.
      const state: MermaidFenceState =
        end.column > 1 && end.line - start.line + 1 === contentLines + 2
          ? "closed"
          : "open";
      node.data = {
        ...node.data,
        hProperties: { ...node.data?.hProperties, dataMermaid: state },
      };
    };
    visit(tree);
  };
}
