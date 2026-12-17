import { parseCodeFence } from "@onyx-ai/shared/utils";
import type { Code, Definition } from "mdast";
import { fromMarkdown } from "mdast-util-from-markdown";
import { toMarkdown } from "mdast-util-to-markdown";
import { visit } from "unist-util-visit";

type Diagram = {
  start: number;
  revealAt: number;
  end: number;
  content: string;
};
type Segment = { kind: "markdown" | "mermaid"; content: string };

function closedDiagram(text: string, node: Code): Diagram | undefined {
  const { language } = parseCodeFence(
    node.lang ?? undefined,
    node.meta ?? undefined,
  );
  const first = node.position?.start;
  const last = node.position?.end;
  if (
    language?.toLowerCase() !== "mermaid" ||
    first?.offset == null ||
    last?.offset == null
  )
    return;
  // CommonMark accepts EOF as an implicit close. Streaming needs a real delimiter.
  const marker = /^(`{3,}|~{3,})/.exec(text.slice(first.offset))?.[1];
  const closingStart = last.offset - last.column + 1;
  const closing = /^( {0,3})(`+|~+)[ \t]*$/.exec(
    text.slice(closingStart, last.offset),
  );
  if (!marker || !closing?.[2]?.startsWith(marker)) return;
  // Trailing markers or a newline can extend the consumed line after the
  // typewriter has already revealed a complete diagram.
  return {
    start: first.offset - first.column + 1,
    revealAt: closingStart + closing[1]!.length + marker.length,
    end:
      last.offset +
      (/^(?:\r\n?|\n)/.exec(text.slice(last.offset))?.[0].length ?? 0),
    content: node.value.trimEnd(),
  };
}

export function mermaidBlocks(text: string) {
  const diagrams: Diagram[] = [];
  const prefixes: string[] = [];
  if (
    !/mermaid|\.mmd/i.test(text) ||
    !/^ {0,3}(?:`{3,}|~{3,})[ \t]*$/m.test(text)
  )
    return { diagrams, prefixes };
  const document = fromMarkdown(text);
  // Each native view parses its own document. Track which definitions
  // its links and images need from other parts of the same answer.
  const definitions = new Map<string, { node: Definition; part: number }>();
  const references: Set<string>[] = [new Set()];
  visit(document, (node, _index, parent) => {
    // Lifting a nested diagram out of a list or quote breaks its parent.
    if (node.type === "code" && parent === document) {
      const diagram = closedDiagram(text, node);
      if (diagram) {
        diagrams.push(diagram);
        references.push(new Set());
      }
      return;
    }
    const part = diagrams.length;
    if (node.type === "definition" && !definitions.has(node.identifier))
      definitions.set(node.identifier, { node, part });
    if (node.type === "linkReference" || node.type === "imageReference")
      references[part]!.add(node.identifier);
  });
  for (const [index, labels] of references.entries()) {
    let prefix = "";
    for (const label of labels) {
      const definition = definitions.get(label);
      if (definition && definition.part !== index)
        prefix += toMarkdown(definition.node);
    }
    prefixes.push(prefix ? prefix + "\n" : "");
  }
  return { diagrams, prefixes };
}

export function splitMermaid(
  text: string,
  { diagrams, prefixes } = mermaidBlocks(text),
): Segment[] {
  const parts: Segment[] = [];
  let offset = 0;
  let index = 0;
  const markdown = (end: number) =>
    parts.push({
      kind: "markdown",
      content: (prefixes[index] ?? "") + text.slice(offset, end),
    });
  for (const { start, revealAt, end, content } of diagrams) {
    if (revealAt > text.length) break;
    if (offset < start) markdown(start);
    parts.push({ kind: "mermaid", content });
    offset = end;
    index++;
  }
  if (offset < text.length || !parts.length) markdown(text.length);
  return parts;
}
