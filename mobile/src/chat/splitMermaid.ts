import { parseCodeFence } from "@onyx-ai/shared/utils";
import { Parser } from "commonmark";

type Diagram = {
  start: number;
  revealAt: number;
  end: number;
  content: string;
};
type Segment = { kind: "markdown" | "mermaid"; content: string };

export function mermaidBlocks(text: string): Diagram[] {
  if (
    !/mermaid|\.mmd/i.test(text) ||
    !/^ {0,3}(?:`{3,}|~{3,})[ \t]*$/m.test(text)
  )
    return [];
  const starts = [0];
  for (const newline of text.matchAll(/\r\n?|\n/g))
    starts.push(newline.index + newline[0].length);
  const diagrams: Diagram[] = [];
  const document = new Parser().parse(text);
  // Only direct children can be lifted out without breaking a list or quote.
  for (let node = document.firstChild; node; node = node.next) {
    if (node.type !== "code_block" || !node.info) continue;
    const { language } = parseCodeFence(
      node.info.split(/\s+/, 1)[0],
      undefined,
    );
    if (language?.toLowerCase() !== "mermaid") continue;
    const [[first], [last]] = node.sourcepos;
    const start = starts[first - 1]!;
    const end = starts[last] ?? text.length;
    // CommonMark also accepts EOF as an implicit close. Wait for the actual
    // matching delimiter before rendering a streamed diagram.
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(
      text.slice(start, starts[first]),
    )?.[1];
    const closingStart = starts[last - 1]!;
    const closing = /^( {0,3})(`+|~+)[ \t]*(?:\r\n?|\n)?$/.exec(
      text.slice(closingStart, end),
    );
    if (!marker || !closing?.[2]?.startsWith(marker)) continue;
    // Once the delimiter matches, extra markers or whitespace can extend
    // the consumed line without hiding a diagram the typewriter already drew.
    const revealAt = closingStart + closing[1]!.length + marker.length;
    diagrams.push({
      start,
      revealAt,
      end,
      content: (node.literal ?? "").trimEnd(),
    });
  }
  return diagrams;
}

export function splitMermaid(
  text: string,
  diagrams = mermaidBlocks(text),
): Segment[] {
  const parts: Segment[] = [];
  let offset = 0;
  for (const { start, revealAt, end, content } of diagrams) {
    if (revealAt > text.length) break;
    if (offset < start)
      parts.push({ kind: "markdown", content: text.slice(offset, start) });
    parts.push({ kind: "mermaid", content });
    offset = end;
  }
  if (offset < text.length || !parts.length)
    parts.push({ kind: "markdown", content: text.slice(offset) });
  return parts;
}
