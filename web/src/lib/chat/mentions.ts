import {
  MAX_MENTIONS_PER_MESSAGE,
  type ComposedMention,
  type Mention,
  type PlacedMention,
} from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";

/** Opens the chat's `@` menu; a picked mention shows as `@name` in the text. */
export const MENTION_TRIGGER = "@";

/** The `@` menu's match: the skills whose full name or last `:` segment
 * starts with the query, ignoring case. `@rev` and `@review-kit:` both find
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

/** Where each mention's tile goes in `text`, in text order. A mention with
 * an `index` stays there when `text` has its `@name` there. Any other mention
 * takes the first `@name` that no other tile holds, wherever it is in a word,
 * so a recorded mention keeps its tile beside `(` or a word typed against it.
 * Longer names go first, so `@code` never takes the start of `@code-review`.
 * Each mention gets at most one tile, and one whose `@name` is gone gets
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
    const token = `${MENTION_TRIGGER}${mention.name}`;
    if (
      mention.index !== undefined &&
      text.startsWith(token, mention.index) &&
      isFree(mention.index, token.length)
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
    const token = `${MENTION_TRIGGER}${mention.name}`;
    let index = text.indexOf(token);
    while (index !== -1 && !isFree(index, token.length))
      index = text.indexOf(token, index + 1);
    if (index !== -1)
      placed.push({ type: mention.type, name: mention.name, index });
  }
  return placed.sort((a, b) => a.index - b.index);
}

/** The pick-only built-in skill that the input bar's Deep Research button
 * sends. The server refuses a question whose pick of it cannot run. */
export const DEEP_RESEARCH_SKILL_NAME = "onyx:deep-research";

/** The mentions with the Deep Research pick, which has no tile, so a
 * message kept outside a request still says that it asked for research. */
export function withDeepResearchPick(
  mentions: readonly ComposedMention[]
): ComposedMention[] {
  return mentions.some((mention) => mention.name === DEEP_RESEARCH_SKILL_NAME)
    ? [...mentions]
    : [...mentions, { type: "skill", name: DEEP_RESEARCH_SKILL_NAME }];
}

/** Each mention once, in order, capped at `MAX_MENTIONS_PER_MESSAGE`.
 * `deepResearch` puts the deep research skill first, which has no tile in
 * the text, so the cap never cuts it. */
export function requestMentions(
  mentions: readonly ComposedMention[],
  deepResearch = false
): Mention[] {
  const unique = new Map<string, Mention>();
  const picked: readonly Pick<ComposedMention, "type" | "name">[] = deepResearch
    ? [{ type: "skill", name: DEEP_RESEARCH_SKILL_NAME }, ...mentions]
    : mentions;
  for (const { type, name } of picked) {
    if (unique.size === MAX_MENTIONS_PER_MESSAGE) break;
    if (!unique.has(`${type}:${name}`))
      unique.set(`${type}:${name}`, { type, name });
  }
  return [...unique.values()];
}
