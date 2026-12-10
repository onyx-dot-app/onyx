"use client";
import type { Element, Root } from "hast";
import { prepareAnswerMarkdown } from "@/lib/answerText/utils";
import { ANSWER_REMARK_PLUGINS } from "@/lib/answerText/remarkPlugins";
import { citationLabel, type CitationResolver } from "./tableCopyUtils";
import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import remarkRehype from "remark-rehype";
import rehypeKatex from "rehype-katex";
import rehypeSanitize from "rehype-sanitize";
import rehypeStringify from "rehype-stringify";

export function handleCopy(event: React.ClipboardEvent<HTMLDivElement>) {
  const selection = window.getSelection();
  if (!selection?.rangeCount) return;

  const range = selection.getRangeAt(0);

  if (event.currentTarget.contains(range.commonAncestorContainer)) {
    event.preventDefault();

    const fragment = range.cloneContents();
    const tempDiv = document.createElement("div");
    tempDiv.appendChild(fragment);

    event.clipboardData.setData("text/html", tempDiv.innerHTML);
    event.clipboardData.setData("text/plain", selection.toString());
  }
}

const tableParser = unified().use(remarkParse).use(remarkGfm);
type MarkdownRoot = ReturnType<typeof tableParser.parse>;

/** Convert only GFM table rows. Everything outside a table stays verbatim. */
function convertMarkdownTablesToTsv(content: string): string {
  if (!content.includes("|")) return content;
  const lines: (string | null)[] = content.split("\n");

  function visit(node: MarkdownRoot | MarkdownRoot["children"][number]) {
    if (node.type !== "table") {
      if ("children" in node) node.children.forEach(visit);
      return;
    }
    // The GFM delimiter line follows the header; it has no row in the AST.
    if (node.position) lines[node.position.start.line] = null;
    for (const row of node.children) {
      if (!row.position) continue;
      const line = row.position.start.line - 1;
      const original = lines[line] ?? "";
      const prefix = original.slice(0, row.position.start.column - 1);
      const cells = row.children.map((cell) => {
        const start = cell.children[0]?.position?.start.offset;
        const end = cell.children.at(-1)?.position?.end.offset;
        return start !== undefined && end !== undefined
          ? content.slice(start, end).replace(/\\\|/g, "|")
          : "";
      });
      lines[line] =
        prefix + cells.join("\t") + (original.endsWith("\r") ? "\r" : "");
    }
  }
  visit(tableParser.parse(content));
  return lines.filter((line) => line !== null).join("\n");
}

/** Render the same Markdown blocks as the answer, without interactive controls. */
export function answerToClipboard(
  blocks: string[],
  resolveCitation: CitationResolver
) {
  const processor = unified()
    .use(remarkParse)
    .use(ANSWER_REMARK_PLUGINS)
    .use(remarkRehype)
    .use(() => (root: Root) => {
      function prepareForCopy(parent: Element | Root) {
        for (const [index, node] of parent.children.entries()) {
          if (node.type !== "element") continue;
          const alert = node.properties.dataAlert;
          if (node.tagName === "blockquote" && typeof alert === "string") {
            node.children.unshift({
              type: "element",
              tagName: "strong",
              properties: {},
              children: [{ type: "text", value: alert.toUpperCase() }],
            });
          }
          const label = node.tagName === "a" && citationLabel(node);
          if (!label) {
            prepareForCopy(node);
            continue;
          }
          const source = resolveCitation(label);
          const text = { type: "text" as const, value: source?.text ?? label };
          if (source?.href) {
            node.properties.href = source.href;
            node.children = [text];
          } else {
            parent.children[index] = text;
          }
        }
      }
      prepareForCopy(root);
    })
    .use(rehypeSanitize)
    .use(rehypeKatex, { output: "mathml", trust: false })
    .use(rehypeStringify);
  return {
    text: blocks.map(convertMarkdownTablesToTsv).join("\n\n"),
    html: blocks
      .map((block) =>
        String(processor.processSync(prepareAnswerMarkdown(block)))
      )
      .join("\n"),
  };
}
