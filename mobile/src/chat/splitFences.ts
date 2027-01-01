import { parseCodeFence } from "@onyx-ai/shared/utils";
import type { Code, Definition } from "mdast";
import { fromMarkdown } from "mdast-util-from-markdown";
import { toMarkdown } from "mdast-util-to-markdown";
import { visit } from "unist-util-visit";

type Visual = "mermaid" | "dil";
type Diagram = {
  kind: Visual;
  start: number;
  revealAt: number;
  end: number;
  content: string;
};
/** A `dil` segment with `pending` is a card that the model still writes. */
type Segment =
  | { kind: "markdown"; content: string }
  | { kind: Visual; content: string; pending?: true };

function visual(node: Code): Visual | undefined {
  const { language } = parseCodeFence(
    node.lang ?? undefined,
    node.meta ?? undefined,
  );
  const kind = language?.toLowerCase();
  return kind === "mermaid" || kind === "dil" ? kind : undefined;
}

function closedDiagram(
  text: string,
  node: Code,
  kind: Visual,
): Diagram | undefined {
  const first = node.position?.start;
  const last = node.position?.end;
  if (first?.offset == null || last?.offset == null) return;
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
    kind,
    start: first.offset - first.column + 1,
    revealAt: closingStart + closing[1]!.length + marker.length,
    end:
      last.offset +
      (/^(?:\r\n?|\n)/.exec(text.slice(last.offset))?.[0].length ?? 0),
    content: node.value.trimEnd(),
  };
}

/**
 * The top-level Mermaid and `dil` fences of an answer. `open` is the start
 * of a last `dil` fence that is not closed yet.
 */
export function fenceBlocks(text: string) {
  const diagrams: Diagram[] = [];
  const prefixes: string[] = [];
  let open: number | undefined;
  if (!/mermaid|\.mmd|dil/i.test(text) || !/^ {0,3}(?:`{3,}|~{3,})/m.test(text))
    return { diagrams, prefixes, open };
  const document = fromMarkdown(text);
  // Each native view parses its own document. Track which definitions
  // its links and images need from other parts of the same answer.
  const definitions = new Map<string, { node: Definition; part: number }>();
  const references: Set<string>[] = [new Set()];
  visit(document, (node, _index, parent) => {
    // Lifting a nested diagram out of a list or quote breaks its parent.
    if (node.type === "code" && parent === document) {
      const kind = visual(node);
      const diagram = kind && closedDiagram(text, node, kind);
      if (diagram) {
        diagrams.push(diagram);
        references.push(new Set());
      } else if (kind === "dil" && node.position?.end.offset === text.length) {
        const start = node.position.start;
        open = start.offset! - start.column + 1;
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
  return { diagrams, prefixes, open };
}

/**
 * The shown part of an answer as Markdown, diagram and card segments. While
 * the answer `streaming`, an open `dil` fence shows as a pending card.
 */
export function splitFences(
  text: string,
  { diagrams, prefixes, open } = fenceBlocks(text),
  streaming = false,
): Segment[] {
  const parts: Segment[] = [];
  let offset = 0;
  let index = 0;
  const markdown = (end: number) =>
    parts.push({
      kind: "markdown",
      content: (prefixes[index] ?? "") + text.slice(offset, end),
    });
  let pendingAt = streaming ? open : undefined;
  for (const { kind, start, revealAt, end, content } of diagrams) {
    // A closed card waits as pending until the typewriter shows its fence.
    if (revealAt > text.length) {
      pendingAt = kind === "dil" ? start : undefined;
      break;
    }
    if (offset < start) markdown(start);
    parts.push({ kind, content });
    offset = end;
    index++;
  }
  if (
    pendingAt === undefined ||
    pendingAt < offset ||
    pendingAt >= text.length
  ) {
    if (offset < text.length || !parts.length) markdown(text.length);
    return parts;
  }
  if (offset < pendingAt) markdown(pendingAt);
  parts.push({ kind: "dil", content: "", pending: true });
  return parts;
}
