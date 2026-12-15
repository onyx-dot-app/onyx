import type { MarkdownAstNode } from "@/lib/answerText/remarkGithubAlerts";
import { parseCodeFence } from "@/lib/answerText/codeFence";
import { endsInOpenCodeFence } from "@/lib/answerText/streamBlocks";

/**
 * How the answer shows a Mermaid fence: `closed` as a diagram, `open` as
 * code until its closing fence arrives.
 */
export type MermaidFenceState = "open" | "closed";

type CodeNode = MarkdownAstNode & {
  lang?: string | null;
  meta?: string | null;
  position?: { end: { offset?: number } };
};

/**
 * Marks each Mermaid fence with `data-mermaid`: its language, read as for
 * any code block (` ```mermaid `, ` ```Mermaid `, ` ```mermaid:flow.mmd `,
 * ` ```flow.mermaid `), and whether it has closed. Every reader of a fence
 * (rendering, find in chat) takes the state from here.
 */
export function remarkMermaidFences() {
  return (tree: MarkdownAstNode, file: { value: unknown }) => {
    const source = file.value;
    if (typeof source !== "string") return;
    const visit = (node: CodeNode) => {
      node.children?.forEach(visit);
      const end = node.position?.end.offset;
      if (
        node.type !== "code" ||
        end === undefined ||
        parseCodeFence(
          node.lang ?? undefined,
          node.meta ?? undefined
        ).language?.toLowerCase() !== "mermaid"
      )
        return;
      const state: MermaidFenceState = endsInOpenCodeFence(source.slice(0, end))
        ? "open"
        : "closed";
      node.data = {
        ...node.data,
        hProperties: { ...node.data?.hProperties, dataMermaid: state },
      };
    };
    visit(tree);
  };
}
