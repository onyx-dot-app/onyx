import type { MarkdownAstNode } from "@/lib/answerText/remarkGithubAlerts";

type CodeNode = MarkdownAstNode & {
  lang?: string | null;
  position?: { start: { offset?: number }; end: { offset?: number } };
};

/**
 * Marks a ```` ```mermaid ```` fence whose closing fence has not arrived,
 * such as one still streaming in, with `data-fence-open`. It shows as code
 * until it closes, and then as a diagram.
 */
export function remarkOpenMermaidFence() {
  return (tree: MarkdownAstNode, file: { value: unknown }) => {
    const source = file.value;
    if (typeof source !== "string") return;
    const visit = (node: CodeNode) => {
      node.children?.forEach(visit);
      const start = node.position?.start.offset;
      const end = node.position?.end.offset;
      if (
        node.type !== "code" ||
        node.lang?.toLowerCase() !== "mermaid" ||
        start === undefined ||
        end === undefined
      )
        return;
      const opener = /`{3,}|~{3,}/y;
      opener.lastIndex = start;
      const marker = opener.exec(source)?.[0] ?? "```";
      const lastLineStart = source.lastIndexOf("\n", end - 1) + 1;
      // The closing fence, after any list indent or quote markers.
      const lastLine = source
        .slice(lastLineStart, end)
        .replace(/^[\s>]*/, "")
        .trimEnd();
      const closed =
        lastLineStart > start &&
        lastLine.length >= marker.length &&
        [...lastLine].every((character) => character === marker[0]);
      if (closed) return;
      node.data = {
        ...node.data,
        hProperties: { ...node.data?.hProperties, dataFenceOpen: true },
      };
    };
    visit(tree);
  };
}
