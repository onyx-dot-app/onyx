import { parseCodeFence } from "./codeFence";

type Segment = { kind: "markdown" | "mermaid"; content: string };

function columnAfter(prefix: string, column = 0): number {
  for (const char of prefix) column += char === "\t" ? 4 - (column % 4) : 1;
  return column;
}

function listContentIndent(line: string): number {
  // CommonMark gives thematic breaks precedence over list markers.
  if (/^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,})$/.test(line)) return 0;
  const item = /^( {0,3}(?:[-+*]|\d{1,9}[.)]))([ \t]+|$)/.exec(line);
  if (!item) return 0;
  const marker = item[1]!.length;
  const content = columnAfter(item[2]!, marker);
  // Blank items and items starting with indented code use one space of padding.
  return item[0].length === line.length || content > marker + 4
    ? marker + 1
    : content;
}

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
    const line = match[1]!;
    const start = match.index!;
    if (!fence) {
      // Only the outer list determines when a top-level fence can resume.
      if (listIndent) {
        const prefix = /^[ \t]*/.exec(line)![0];
        if (prefix.length === line.length || columnAfter(prefix) >= listIndent)
          continue;
      }
      listIndent = listContentIndent(line);
      if (listIndent) continue;
    }
    const delimiter = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (!delimiter) continue;
    const marker = delimiter[1]!;
    const info = delimiter[2]!.trim();
    if (!fence) {
      if (marker[0] === "`" && info.includes("`")) continue;
      fence = {
        marker,
        diagram:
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
