import { unified } from "unified";
import remarkParse from "remark-parse";
import { parseCodeFence, type CodeFence } from "@/lib/answerText/codeFence";
import { MENTION_TRIGGER, placeMentions } from "@/lib/chat/mentions";
import type { ComposedMention, PlacedMention } from "@/lib/chat/types";

type UserCode = { kind: "code"; text: string } & CodeFence;
type Prose = { kind: "text"; start: number; text: string };
type Inline = string | (PlacedMention & { token: string });
type UserMessagePart = UserCode | { kind: "text"; inline: Inline[] };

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
  const blocks = splitUserBlocks(text);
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
    const inline: Inline[] = [];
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
    return { kind: "text", inline };
  });
}
