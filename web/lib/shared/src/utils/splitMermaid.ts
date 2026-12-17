import { parseCodeFence } from "./codeFence";

type Segment = { kind: "markdown" | "mermaid"; content: string };

/** Split only complete top-level diagrams. Preserve other fences and incomplete input verbatim. */
export function splitMermaid(text: string): Segment[] {
  if (!/mermaid|\.mmd/i.test(text))
    return [{ kind: "markdown", content: text }];
  const parts: Segment[] = [];
  let offset = 0;
  let fence:
    | { marker: string; diagram: boolean; start: number; body: number }
    | undefined;
  let listIndent = 0;
  for (const match of text.matchAll(/^([^\r\n]*)(?:\r?\n|$)/gm)) {
    let line = match[1]!;
    const start = match.index!;
    // A nested item still belongs to the outer list. Its marker must not
    // change where a following top-level fence can start.
    if (listIndent) {
      const indent = line.search(/\S/);
      if (indent !== -1 && indent < listIndent) {
        listIndent = 0;
        fence = undefined;
      }
    }
    if (!fence && !listIndent) {
      const item = /^ {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+/.exec(line);
      if (item) listIndent = item[0].length;
    }
    if (listIndent) line = line.slice(listIndent);
    const delimiter = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (!delimiter) continue;
    const marker = delimiter[1]!;
    const info = delimiter[2]!.trim();
    if (!fence) {
      if (marker[0] === "`" && info.includes("`")) continue;
      fence = {
        marker,
        diagram:
          !listIndent &&
          parseCodeFence(
            info.split(/\s+/, 1)[0],
            undefined
          ).language?.toLowerCase() === "mermaid",
        start,
        body: start + match[0].length,
      };
    } else if (!info && marker.startsWith(fence.marker)) {
      if (fence.diagram) {
        if (offset < fence.start)
          parts.push({
            kind: "markdown",
            content: text.slice(offset, fence.start),
          });
        parts.push({
          kind: "mermaid",
          content: text.slice(fence.body, start).trimEnd(),
        });
        offset = start + match[0].length;
      }
      fence = undefined;
    }
  }
  if (offset < text.length || !parts.length)
    parts.push({ kind: "markdown", content: text.slice(offset) });
  return parts;
}
