import { type Packet, PacketType } from "@/app/app/services/streamingModels";

// A closed line of only bold text, or a closed heading. An open last line
// can still grow into a sentence, so it is not a title yet.
const SECTION_TITLE = /(?:\*\*([^*\n]+)\*\*[ \t]*\n|#{1,6}[ \t]+([^\n]+)\n)/y;

const CODE_FENCE = /^ {0,3}(`{3,}|~{3,})([^\n]*)/gm;

// Code blocks as [start, end) ranges. A block closes only on a bare fence
// of its own character that is at least as long as its opening one.
function codeBlocks(text: string): [number, number][] {
  const blocks: [number, number][] = [];
  let open: { fence: string; start: number } | null = null;
  for (const match of text.matchAll(CODE_FENCE)) {
    const fence = match[1] ?? "";
    if (open === null) {
      open = { fence, start: match.index };
    } else if (
      fence[0] === open.fence[0] &&
      fence.length >= open.fence.length &&
      !(match[2] ?? "").trim()
    ) {
      blocks.push([open.start, match.index]);
      open = null;
    }
  }
  if (open !== null) blocks.push([open.start, Infinity]);
  return blocks;
}

/** The reasoning text a step's packets carry so far. */
export function reasoningText(packets: Packet[]): string {
  let text = "";
  for (const packet of packets) {
    if (packet.obj.type === PacketType.REASONING_DELTA) {
      text += packet.obj.reasoning;
    }
  }
  return text;
}

interface ReasoningSection {
  title: string;
  /** Where the title's line starts and where the text after it starts. */
  start: number;
  end: number;
}

/**
 * The reasoning's latest section title that is not inside a code block, where
 * a `# comment` is code. It scans line starts from the end, so a long text
 * with a late title is cheap.
 */
function latestSection(text: string): ReasoningSection | null {
  let blocks: [number, number][] | null = null;
  let lineStart = text.lastIndexOf("\n") + 1;
  for (;;) {
    SECTION_TITLE.lastIndex = lineStart;
    const match = SECTION_TITLE.exec(text);
    const title = match
      ? (match[1] ?? match[2] ?? "")
          .replace(/[*_`]/g, "")
          .replace(/\s+/g, " ")
          .trim()
          .replace(/:$/, "")
      : "";
    if (match && title) {
      blocks ??= codeBlocks(text);
      const start = lineStart;
      const inCode = blocks.some(([from, to]) => from < start && start < to);
      if (!inCode) return { title, start, end: start + match[0].length };
    }
    if (lineStart === 0) return null;
    lineStart = lineStart === 1 ? 0 : text.lastIndexOf("\n", lineStart - 2) + 1;
  }
}

/** Closes the last line of ended reasoning, so a title on it counts. */
function closed(text: string, ended: boolean): string {
  return ended && !text.endsWith("\n") ? `${text}\n` : text;
}

/**
 * The title of the reasoning's latest section, such as "Planning the answer"
 * for `**Planning the answer**` or `## Planning the answer`. It changes only
 * when a new section starts. Empty while the reasoning has no title.
 */
export function reasoningPreview(text: string, ended = false): string {
  return latestSection(closed(text, ended))?.title ?? "";
}

/**
 * The reasoning a step's body shows under `reasoningPreview` as its title:
 * without the title's line when the reasoning opens with it.
 */
export function reasoningBody(text: string, ended = false): string {
  const whole = closed(text, ended);
  const section = latestSection(whole);
  if (section === null || whole.slice(0, section.start).trim()) return text;
  return whole.slice(section.end).replace(/^\n+/, "");
}
