import {
  MAX_MENTIONS_PER_MESSAGE,
  type ComposedMention,
  type Mention,
  type PlacedMention,
} from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";

/** Opens the chat's `/` menu; a picked mention shows as `/name` in the text. */
export const MENTION_TRIGGER = "/";

/** Messages sent before `/` hold their mentions as `@name`, so placement
 * accepts both. The composer writes only `MENTION_TRIGGER`. */
const PLACEABLE_TRIGGERS: readonly string[] = [MENTION_TRIGGER, "@"];

/** The `/` menu's match: the skills whose full name or last `:` segment
 * starts with the query, ignoring case. `/rev` and `/review-kit:` both find
 * `review-kit:review`. */
export function filterMentionEntries(
  entries: PickerSections,
  query: string
): PickerSections {
  const prefix = query.toLowerCase();
  return {
    ...entries,
    skills: entries.skills.filter((skill) => {
      const name = skill.name.toLowerCase();
      return (
        name.startsWith(prefix) ||
        name.slice(name.lastIndexOf(":") + 1).startsWith(prefix)
      );
    }),
  };
}

function hasToken(text: string, name: string, index: number): boolean {
  return (
    PLACEABLE_TRIGGERS.includes(text.charAt(index)) &&
    text.startsWith(name, index + 1)
  );
}

/** Where each mention's tile goes in `text`, in text order. A mention with
 * an `index` stays there when `text` has its `/name` there. Any other mention
 * takes the first `/name` that no other tile holds, wherever it is in a word,
 * so a recorded mention keeps its tile beside `(` or a word typed against it.
 * Longer names go first, so `/code` never takes the start of `/code-review`.
 * Each mention gets at most one tile, and one whose `/name` is gone gets
 * none. Text never mentions anything; this only places picked mentions. */
export function placeMentions(
  text: string,
  mentions: readonly ComposedMention[]
): PlacedMention[] {
  const placed: PlacedMention[] = [];
  const isFree = (index: number, length: number) =>
    placed.every(
      (tile) =>
        index + length <= tile.index ||
        tile.index + MENTION_TRIGGER.length + tile.name.length <= index
    );
  const unplaced: ComposedMention[] = [];
  for (const mention of mentions) {
    const length = MENTION_TRIGGER.length + mention.name.length;
    if (
      mention.index !== undefined &&
      hasToken(text, mention.name, mention.index) &&
      isFree(mention.index, length)
    )
      placed.push({
        type: mention.type,
        name: mention.name,
        index: mention.index,
      });
    else unplaced.push(mention);
  }
  unplaced.sort((a, b) => b.name.length - a.name.length);
  for (const mention of unplaced) {
    const length = MENTION_TRIGGER.length + mention.name.length;
    let index = 0;
    while (
      index < text.length &&
      !(hasToken(text, mention.name, index) && isFree(index, length))
    )
      index++;
    if (index < text.length)
      placed.push({ type: mention.type, name: mention.name, index });
  }
  return placed.sort((a, b) => a.index - b.index);
}

/** The mentions a request sends: each one once, in order, without its
 * place in the text, and only the first `MAX_MENTIONS_PER_MESSAGE`. The send
 * and pending-message requests call it, so every entry path is bounded. */
export function requestMentions(
  mentions: readonly ComposedMention[]
): Mention[] {
  const unique = new Map<string, Mention>();
  for (const { type, name } of mentions) {
    if (unique.size === MAX_MENTIONS_PER_MESSAGE) break;
    if (!unique.has(`${type}:${name}`))
      unique.set(`${type}:${name}`, { type, name });
  }
  return [...unique.values()];
}

/** A new chat whose composer starts with the skill picked as a mention.
 * `name` is the skill's mention name (`skill`, `plugin:skill`, `onyx:pptx`);
 * the composer drops a name its `/` menu does not offer. */
export function skillChatHref(name: string): `/app?${string}` {
  return `/app?${new URLSearchParams({ [SEARCH_PARAM_NAMES.SKILL]: name }).toString()}`;
}
