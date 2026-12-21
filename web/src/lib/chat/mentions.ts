import {
  MAX_MENTIONS_PER_MESSAGE,
  type ComposedMention,
  type ComposedMessage,
  type LibraryMention,
  type Mention,
  type PlacedMention,
  type TileMention,
} from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";

/** Opens the chat's `/` menu; a picked mention shows as `/name` in the text. */
export const MENTION_TRIGGER = "/";

/** Opens the chat's `@` menu, which attaches a Library file or folder. */
export const LIBRARY_TRIGGER = "@";

/** Messages sent before `/` hold their mentions as `@name`, so placement
 * accepts both. The composer writes only `MENTION_TRIGGER`. */
const PLACEABLE_TRIGGERS: readonly string[] = [MENTION_TRIGGER, "@"];

const WORD_OPENERS = `([{"'“‘`;

/** The `/` menu's match, ignoring case: the skills whose name, read from the
 * start of any `:` segment, starts with the query, and the integrations with
 * a word of the name that does. A plugin command's last segment also matches
 * without its `command-` prefix. `/deep`, `/run` and `/onyx:deep` all find
 * `onyx:deep-research:run`, `/rev` finds `kit:command-review`, and `/cal`
 * finds Google Calendar. */
export function filterMentionEntries(
  entries: PickerSections,
  query: string
): PickerSections {
  const prefix = query.toLowerCase();
  return {
    skills: entries.skills.filter((skill) => {
      const segments = skill.name.toLowerCase().split(":");
      return (
        segments.some((_, index) =>
          segments.slice(index).join(":").startsWith(prefix)
        ) || (segments.at(-1) ?? "").replace(/^command-/, "").startsWith(prefix)
      );
    }),
    integrations: entries.integrations.filter(({ integration }) =>
      integration.name
        .toLowerCase()
        .split(/\s+/)
        .some((word) => word.startsWith(prefix))
    ),
  };
}

/** A Library file or folder attached to a message, shown as a card. */
export function isLibraryMention(mention: Mention): mention is LibraryMention {
  return mention.type === "library_file" || mention.type === "library_folder";
}

/** The mention that attaches a Library file or folder. */
export function libraryItemMention(item: {
  kind: "file" | "folder";
  id: string;
  name: string;
}): LibraryMention {
  return item.kind === "folder"
    ? { type: "library_folder", folder_id: item.id, name: item.name }
    : { type: "library_file", artifact_id: item.id, name: item.name };
}

/** The Library file or folder that a mention attaches, as `useOpenLibraryItem`
 * opens it. */
export function libraryMentionTarget(
  mention: LibraryMention
): { fileId: string } | { folderId: string } {
  return mention.type === "library_folder"
    ? { folderId: mention.folder_id }
    : { fileId: mention.artifact_id };
}

/** What a mention names: a skill by its name, an integration or a Library
 * file by its id. */
export function mentionKey(mention: Mention): string {
  switch (mention.type) {
    case "skill":
      return `skill:${mention.name}`;
    case "integration":
      return `integration:${mention.integration_id}`;
    case "library_file":
      return `library_file:${mention.artifact_id}`;
    case "library_folder":
      return `library_folder:${mention.folder_id}`;
  }
}

/** A mention without the fields a record or a tile adds. */
export function bareMention(mention: TileMention): TileMention;
export function bareMention(mention: Mention): Mention;
export function bareMention(mention: Mention): Mention {
  switch (mention.type) {
    case "skill":
      return { type: "skill", name: mention.name };
    case "integration":
      return {
        type: "integration",
        integration_id: mention.integration_id,
        name: mention.name,
      };
    case "library_file":
      return {
        type: "library_file",
        artifact_id: mention.artifact_id,
        name: mention.name,
      };
    case "library_folder":
      return {
        type: "library_folder",
        folder_id: mention.folder_id,
        name: mention.name,
      };
  }
}

/** The message without the whitespace before and after its text. A mention's
 * index counts from the start of the text, so each one moves with it. */
export function trimComposedMessage<T extends ComposedMessage>(composed: T): T {
  const message = composed.message.trim();
  if (message === composed.message) return composed;
  const removed = composed.message.length - composed.message.trimStart().length;
  return {
    ...composed,
    message,
    mentions: removed
      ? composed.mentions.map((mention) =>
          mention.index === undefined
            ? mention
            : { ...mention, index: mention.index - removed }
        )
      : composed.mentions,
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
 * takes the first `/name` that no other tile holds and that starts a word
 * (only opening brackets or quotes before it in its word), so a URL path or an email
 * address keeps its text. With none, it takes the first free one inside a
 * word, so a recorded mention keeps its tile beside a word typed against it.
 * Longer names go first, so `/code` never takes the start of `/code-review`.
 * Each mention gets at most one tile, and one whose `/name` is gone gets
 * none. Text never mentions anything; this only places picked mentions. */
export function placeMentions(
  text: string,
  mentions: readonly ComposedMention[],
  // A recovered mention belongs in prose. Explicit positions still refer to the whole message.
  prose: readonly { start: number; text: string }[] = [{ start: 0, text }]
): PlacedMention[] {
  const placed: PlacedMention[] = [];
  const isFree = (index: number, length: number) =>
    placed.every(
      (tile) =>
        index + length <= tile.index ||
        tile.index + MENTION_TRIGGER.length + tile.name.length <= index
    );
  const unplaced: (TileMention & { index?: number })[] = [];
  for (const mention of mentions) {
    // A mention with no text to hold, such as a pending one saved without
    // its name, gets no tile; nor does an attached Library file or folder.
    if (isLibraryMention(mention) || !mention.name) continue;
    const length = MENTION_TRIGGER.length + mention.name.length;
    if (
      mention.index !== undefined &&
      hasToken(text, mention.name, mention.index) &&
      isFree(mention.index, length)
    )
      placed.push({ ...bareMention(mention), index: mention.index });
    else unplaced.push(mention);
  }
  unplaced.sort((a, b) => b.name.length - a.name.length);
  // A word start has only opening brackets or quotes between it and the
  // whitespace before it, so a URL path or an email address is not one.
  const startsWord = (at: number) => {
    let start = at;
    while (start > 0 && WORD_OPENERS.includes(text.charAt(start - 1))) start--;
    return start === 0 || /\s/.test(text.charAt(start - 1));
  };
  const recover = (name: string) => {
    let firstWord: number | undefined;
    let firstToken: number | undefined;
    for (const trigger of PLACEABLE_TRIGGERS) {
      const token = trigger + name;
      for (const run of prose) {
        for (
          let offset = run.text.indexOf(token);
          offset !== -1;
          offset = run.text.indexOf(token, offset + 1)
        ) {
          const at = run.start + offset;
          if (!isFree(at, token.length)) continue;
          if (startsWord(at)) {
            if (trigger === MENTION_TRIGGER) return at;
            firstWord ??= at;
          }
          firstToken ??= at;
        }
      }
    }
    return firstWord ?? firstToken;
  };
  for (const mention of unplaced) {
    const index = recover(mention.name);
    if (index !== undefined) placed.push({ ...bareMention(mention), index });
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
  for (const mention of mentions) {
    if (unique.size === MAX_MENTIONS_PER_MESSAGE) break;
    const key = mentionKey(mention);
    if (!unique.has(key)) unique.set(key, bareMention(mention));
  }
  return [...unique.values()];
}

/** A new chat whose composer starts with the skill picked as a mention.
 * `name` is the skill's mention name (`skill`, `plugin:skill`, `onyx:pptx`);
 * the composer drops a name its `/` menu does not offer. */
export function skillChatHref(name: string): `/app?${string}` {
  return `/app?${new URLSearchParams({ [SEARCH_PARAM_NAMES.SKILL]: name }).toString()}`;
}
