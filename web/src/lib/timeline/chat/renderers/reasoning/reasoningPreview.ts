import { type Packet, PacketType } from "@/app/app/services/streamingModels";

/** A section title: a line of only bold text, or a closed heading. */
const SECTION_TITLE =
  /(?:\*\*([^*\n]+)\*\*[ \t]*(?:\n|$)|#{1,6}[ \t]+([^\n]+)\n)/y;

const CODE_FENCE = /^ {0,3}(?:```|~~~)/gm;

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
  let fences: number[] | null = null;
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
      fences ??= Array.from(text.matchAll(CODE_FENCE), (fence) => fence.index);
      const start = lineStart;
      const inCode = fences.filter((fence) => fence < start).length % 2 === 1;
      if (!inCode) return { title, start, end: start + match[0].length };
    }
    if (lineStart === 0) return null;
    lineStart = lineStart === 1 ? 0 : text.lastIndexOf("\n", lineStart - 2) + 1;
  }
}

/**
 * The title of the reasoning's latest section, such as "Planning the answer"
 * for `**Planning the answer**` or `## Planning the answer`. It changes only
 * when a new section starts. Empty while the reasoning has no title.
 */
export function reasoningPreview(text: string): string {
  return latestSection(text)?.title ?? "";
}

/**
 * The reasoning a step's body shows under `reasoningPreview` as its title:
 * without the title's line when the reasoning opens with it.
 */
export function reasoningBody(text: string): string {
  const section = latestSection(text);
  if (section === null || text.slice(0, section.start).trim()) return text;
  return text.slice(section.end).replace(/^\n+/, "");
}
