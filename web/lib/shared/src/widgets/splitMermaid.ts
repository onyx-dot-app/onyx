type Segment = { kind: "markdown" | "mermaid"; content: string };

/** Split only complete top-level diagrams. Preserve other fences and incomplete input verbatim. */
export function splitMermaid(text: string): Segment[] {
  if (!/mermaid/i.test(text)) return [{ kind: "markdown", content: text }];
  const parts: Segment[] = [];
  let offset = 0;
  let fence:
    | { marker: string; diagram: boolean; start: number; body: number }
    | undefined;
  let inList = false;
  for (const match of text.matchAll(/^([^\r\n]*)(?:\r?\n|$)/gm)) {
    let line = match[1]!;
    const start = match.index!;
    if (!fence) {
      const item = /^ {0,3}(?:[-+*]|\d{1,9}[.)])\s+/.exec(line);
      if (item) {
        inList = true;
        line = line.slice(item[0].length);
      } else if (/^\S/.test(line)) inList = false;
    }
    const delimiter = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (!delimiter) continue;
    const marker = delimiter[1]!;
    const info = delimiter[2]!.trim();
    if (!fence) {
      if (marker[0] === "`" && info.includes("`")) continue;
      fence = {
        marker,
        diagram: !inList && info.toLowerCase() === "mermaid",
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
