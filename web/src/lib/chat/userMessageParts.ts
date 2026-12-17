import { unified } from "unified";
import remarkParse from "remark-parse";
import { parseCodeFence, type CodeFence } from "@/lib/answerText/codeFence";
import { MENTION_TRIGGER, placeMentions } from "@/lib/chat/mentions";
import type { ComposedMention, PlacedMention } from "@/lib/chat/types";
import { TILE_PLACEHOLDER } from "@/lib/contentEditable";
import {
  inlineMarks,
  linkLabels,
  linkRun,
  markName,
  markRuns,
} from "@/lib/richInputMarks";

type UserCode = { kind: "code"; text: string } & CodeFence;
type Prose = { kind: "text"; start: number; text: string };
type MentionRun = PlacedMention & {
  token: string;
  /** The mention is in a quoted line. */
  quoted?: boolean;
};
/** A run of prose with one set of marks, without the Markdown delimiters. */
export interface StyledText {
  text: string;
  /** The `data-md` value (`lib/richInputMarks.ts`), or `""` for plain text. */
  marks: string;
  /** The target of a link, when it is an `http(s)` URL. */
  href?: string;
}
export type Inline = StyledText | MentionRun;
type UserMessagePart = UserCode | { kind: "text"; inline: Inline[] };

/** Reads the marks of `runs` as the composer does, across the mentions, and
 * drops the delimiters. */
function styleInline(runs: (string | MentionRun)[]): Inline[] {
  const source = runs
    .map((run) => (typeof run === "string" ? run : TILE_PLACEHOLDER))
    .join("");
  const flags = inlineMarks(source);
  // A mention is one placeholder in `source`. A link target reads the
  // mention's own text there.
  const tokens = new Map<number, string>();
  let position = 0;
  for (const run of runs) {
    if (typeof run !== "string") tokens.set(position, run.token);
    position += typeof run === "string" ? run.length : TILE_PLACEHOLDER.length;
  }
  const original = (from: number, to: number) => {
    let text = "";
    for (let at = from; at < to; at++) text += tokens.get(at) ?? source[at];
    return text;
  };
  // A URL in text that is not a label keeps its own target. A target starts
  // after the `](` that ends its label.
  const labels = linkLabels(source, flags).map((label) => ({
    ...label,
    href: original(label.end + 2, label.end + 2 + label.href.length),
  }));

  const inline: Inline[] = [];
  let offset = 0;
  // The labels and the runs are in text order, so one pass reads both.
  let nextLabel = 0;
  for (const run of runs) {
    if (typeof run !== "string") {
      const names = markName(flags[offset] ?? 0).split(" ");
      // A mention in the target of a link does not show, as the target
      // does not. The link's `href` holds its text.
      if (!names.includes("delimiter")) {
        const quoted = names.includes("quote");
        inline.push(quoted ? { ...run, quoted } : run);
      }
      offset += TILE_PLACEHOLDER.length;
      continue;
    }
    let start = offset;
    offset += run.length;
    for (const { text, name } of markRuns(run, flags, start)) {
      const at = start;
      start += text.length;
      if (name.startsWith("delimiter")) continue;
      const styled: StyledText = { text, marks: name };
      if (name.split(" ").includes("link")) {
        while ((labels[nextLabel]?.end ?? Infinity) <= at) nextLabel++;
        const candidate = labels[nextLabel];
        const label =
          candidate && at >= candidate.start ? candidate : undefined;
        // A bare URL is its own target. A mention or a mark can split it
        // into runs, and each run opens the whole URL.
        const href = label ? label.href : original(...linkRun(flags, at));
        if (/^https?:\/\//i.test(href)) styled.href = href;
      }
      inline.push(styled);
    }
  }
  return inline;
}

/** The ranges of `inline`, as a first index and an end index, that hold
 * quoted lines one after the other. A view draws one bar beside each. */
export function quoteRanges(inline: readonly Inline[]): [number, number][] {
  const ranges: [number, number][] = [];
  let start = -1;
  let last = -1;
  inline.forEach((run, index) => {
    const quoted =
      "marks" in run ? run.marks.split(" ").includes("quote") : run.quoted;
    if (quoted) {
      if (start < 0) start = index;
      last = index;
      return;
    }
    // The line breaks between two quoted lines are in the range.
    const joins = "marks" in run && !run.marks && /^\n+$/.test(run.text);
    if (start < 0 || joins) return;
    ranges.push([start, last + 1]);
    start = -1;
  });
  if (start >= 0) ranges.push([start, last + 1]);
  return ranges;
}

const parser = unified().use(remarkParse);
const FENCE = /^ {0,3}(?:`{3,}|~{3,})/m;

/** Only top-level fenced code is formatted. All surrounding user input stays literal. */
function splitUserBlocks(text: string): (Prose | UserCode)[] {
  if (!FENCE.test(text)) return [{ kind: "text", start: 0, text }];

  const blocks: (Prose | UserCode)[] = [];
  let cursor = 0;
  for (const node of parser.parse(text).children) {
    if (node.type !== "code" || !node.position) continue;
    const { start, end } = node.position;
    if (start.offset === undefined || end.offset === undefined) continue;
    // Indented code has the same AST node type but starts on whitespace.
    if (text[start.offset] !== "`" && text[start.offset] !== "~") continue;
    const lineStart = start.offset - (start.column - 1);
    // The layout supplies the gap before and after a fence. Preserve other whitespace.
    const preceding = text.slice(cursor, lineStart);
    const lastText = preceding.trimEnd().length;
    const separator = preceding.slice(lastText).search(/[\r\n]/);
    const before =
      separator < 0 ? preceding : preceding.slice(0, lastText + separator);
    if (before) blocks.push({ kind: "text", start: cursor, text: before });
    blocks.push({
      kind: "code",
      text: node.value,
      ...parseCodeFence(node.lang ?? undefined, node.meta ?? undefined),
    });
    cursor =
      end.offset +
      (text.slice(end.offset).match(/^(?:[ \t]*(?:\r\n|[\r\n]))+/)?.[0]
        .length ?? 0);
  }
  if (cursor < text.length)
    blocks.push({ kind: "text", start: cursor, text: text.slice(cursor) });
  return blocks;
}

/** The bubble and find consume the same literal runs, displayed mentions and fenced source. */
export function userMessageParts(
  text: string,
  mentions: readonly ComposedMention[] = []
): UserMessagePart[] {
  // The composer reads each line break of its editor as a newline, the
  // browser's filler break after the last line too, so a sent message can
  // end in newlines. Literal text would show them as empty lines.
  const blocks = splitUserBlocks(text.trimEnd());
  const placed = mentions.length
    ? placeMentions(
        text,
        mentions,
        blocks.filter((block) => block.kind === "text")
      )
    : [];
  let tileIndex = 0;
  return blocks.map((block) => {
    if (block.kind === "code") return block;
    const inline: (string | MentionRun)[] = [];
    let offset = 0;
    for (; tileIndex < placed.length; tileIndex++) {
      const mention = placed[tileIndex]!;
      const start = mention.index - block.start;
      if (start < 0) continue;
      if (start >= block.text.length) break;
      if (offset < start) inline.push(block.text.slice(offset, start));
      offset = start + MENTION_TRIGGER.length + mention.name.length;
      inline.push({ ...mention, token: block.text.slice(start, offset) });
    }
    if (offset < block.text.length) inline.push(block.text.slice(offset));
    return { kind: "text", inline: styleInline(inline) };
  });
}
