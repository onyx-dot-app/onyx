"use client";
import type { Element, Root, Text } from "hast";
import {
  buildImgUrl,
  extractChatImageFileId,
} from "@/app/app/components/files/images/utils";
import {
  ensureHrefProtocol,
  isBareRelativeHref,
  transformLinkUri,
} from "@/lib/utils";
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
  // Keep separators verbatim, including mixed CR, LF, and CRLF.
  const lines = content.split(/(\r\n|\r|\n)/);

  function visit(node: MarkdownRoot | MarkdownRoot["children"][number]) {
    if (node.type !== "table") {
      if ("children" in node) node.children.forEach(visit);
      return;
    }
    // The GFM delimiter line follows the header; it has no row in the AST.
    if (node.position) {
      const delimiter = node.position.start.line * 2;
      lines[delimiter - 1] = "";
      lines[delimiter] = "";
    }
    for (const row of node.children) {
      if (!row.position) continue;
      const line = (row.position.start.line - 1) * 2;
      const original = lines[line] ?? "";
      const prefix = original.slice(0, row.position.start.column - 1);
      const cells = row.children.map((cell) => {
        const start = cell.children[0]?.position?.start.offset;
        const end = cell.children.at(-1)?.position?.end.offset;
        return start !== undefined && end !== undefined
          ? content.slice(start, end).replace(/\\\|/g, "|")
          : "";
      });
      lines[line] = prefix + cells.join("\t");
    }
  }
  visit(tableParser.parse(content));
  return lines.join("");
}

const answerParser = unified()
  .use(remarkParse)
  .use(ANSWER_REMARK_PLUGINS)
  // The sanitizer prefixes generated IDs and ARIA references once, per block.
  .use(remarkRehype, { clobberPrefix: "" });

function clipboardLink(
  node: Element,
  resolveCitation: CitationResolver,
  idPrefix: string
): Element | Text {
  const label = citationLabel(node);
  if (label) {
    const source = resolveCitation(label);
    const text: Text = { type: "text", value: source?.text ?? label };
    if (!source?.href) return text;
    node.properties.href = source.href;
    node.children = [text];
  }
  const href = node.properties.href;
  if (typeof href !== "string") return node;
  if (href.startsWith("#")) {
    node.properties.href = "#" + idPrefix + href.slice(1);
    return node;
  }
  if (
    !label &&
    node.children.length === 1 &&
    node.children[0]?.type === "text"
  ) {
    const name = node.children[0].value;
    const fileId = extractChatImageFileId(href, name);
    if (fileId) {
      return {
        type: "element",
        tagName: "img",
        properties: { src: buildImgUrl(fileId), alt: name },
        children: [],
      };
    }
  }
  const safe = transformLinkUri(href);
  node.properties.href =
    safe && !isBareRelativeHref(safe) ? ensureHrefProtocol(safe) : undefined;
  return node;
}

function prepareClipboardElements(
  parent: Element | Root,
  resolveCitation: CitationResolver,
  idPrefix: string
) {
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
    if (node.tagName === "a") {
      parent.children[index] = clipboardLink(node, resolveCitation, idPrefix);
      continue;
    }
    prepareClipboardElements(node, resolveCitation, idPrefix);
  }
}

/** Render the same Markdown blocks as the answer, without interactive
 * controls. A block of `blockResolvers` resolves its citations with its own
 * resolver, such as a named agent's answer, whose numbers are its own run's. */
export function answerToClipboard(
  blocks: string[],
  resolveCitation: CitationResolver,
  blockResolvers: readonly (CitationResolver | undefined)[] = []
) {
  return {
    text: blocks.map(convertMarkdownTablesToTsv).join("\n\n"),
    html: blocks
      .map((block, index) => {
        const idPrefix = `user-content-${index}-`;
        const processor = answerParser()
          .use(
            () => (root: Root) =>
              prepareClipboardElements(
                root,
                blockResolvers[index] ?? resolveCitation,
                idPrefix
              )
          )
          .use(rehypeSanitize, { clobberPrefix: idPrefix })
          .use(rehypeKatex, { output: "mathml", trust: false })
          .use(rehypeStringify);
        return String(processor.processSync(prepareAnswerMarkdown(block)));
      })
      .join("\n"),
  };
}
