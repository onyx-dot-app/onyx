import type { Properties } from "hast";
import type { MarkdownAstNode } from "@/lib/answerText/remarkGithubAlerts";
import { parseCodeFence } from "@onyx-ai/shared/utils";

/**
 * How the answer shows a Mermaid fence: `closed` as a diagram, `open` as
 * code until its closing fence arrives.
 */
type MermaidFenceState = "open" | "closed";

type CodeNode = MarkdownAstNode & {
  lang?: string | null;
  meta?: string | null;
  position?: {
    start: { line: number; offset?: number };
    end: { line: number; offset?: number };
  };
};

/** The `data-mermaid` state that `remarkMermaidFences` set, if any. */
export function readMermaidFenceState(
  value: Properties[string]
): MermaidFenceState | undefined {
  return value === "open" || value === "closed" ? value : undefined;
}

/**
 * Marks each Mermaid fence with `data-mermaid`, and each `dil` card with
 * `data-interactive`: its language, read as for
 * any code block (` ```mermaid `, ` ```Mermaid `, ` ```mermaid:flow.mmd `,
 * ` ```flow.mermaid `), and whether a closing fence ended it. Every reader of
 * a fence (rendering, find in chat) takes the state from here. Reads the
 * source text, so a caller passes it along with the tree.
 */
export function remarkMermaidFences() {
  return (tree: MarkdownAstNode, file: { value: unknown }) => {
    const source = file.value;
    if (typeof source !== "string") {
      if (process.env.NODE_ENV !== "production")
        throw new Error("remarkMermaidFences needs the markdown source");
      return;
    }
    const visit = (node: CodeNode) => {
      node.children?.forEach(visit);
      const start = node.position?.start;
      const end = node.position?.end;
      const language = parseCodeFence(
        node.lang ?? undefined,
        node.meta ?? undefined
      ).language?.toLowerCase();
      const dil = language === "dil";
      if (
        node.type !== "code" ||
        start?.offset === undefined ||
        end?.offset === undefined ||
        (!dil && language !== "mermaid")
      )
        return;
      const opener = /`{3,}|~{3,}/y;
      opener.lastIndex = start.offset;
      const marker = opener.exec(source)?.[0] ?? "```";
      // The last line, without its block quote markers and indent.
      const lastLineStart =
        Math.max(
          source.lastIndexOf("\n", end.offset - 1),
          source.lastIndexOf("\r", end.offset - 1)
        ) + 1;
      const lastLine = source
        .slice(lastLineStart, end.offset)
        .replace(/^(?:[ \t]*>)*[ \t]*/, "");
      const closer = /^(`+|~+)[ \t]*$/.exec(lastLine)?.[1];
      // A closing fence ends it: its last line is one, and remark kept that
      // line out of the content (a deeper indented one is content). Empty
      // content holds no such line.
      const closed =
        closer !== undefined &&
        closer[0] === marker[0] &&
        closer.length >= marker.length &&
        (!node.value ||
          end.line - start.line - 1 === node.value.split(/\r\n|\r|\n/).length);
      const state: MermaidFenceState = closed ? "closed" : "open";
      node.data = {
        ...node.data,
        hProperties: {
          ...node.data?.hProperties,
          ...(dil ? { dataInteractive: state } : { dataMermaid: state }),
        },
      };
    };
    visit(tree);
  };
}
