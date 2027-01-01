import {
  MAX_AGENT_MENTIONS,
  MAX_MENTIONS_PER_MESSAGE,
  type ComposedMention,
  type ComposedMessage,
  type Mention,
  type MessageMention,
  type PlacedMention,
} from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";
import type { MinimalAgent } from "@/lib/agents/types";
import { escapeRegex } from "@/lib/sidebar/utils";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";

/** Opens the chat's `/` menu; a picked mention shows as `/name` in the text. */
export const MENTION_TRIGGER = "/";
/** Opens the placeholder menu of a prompt field. */
export const PLACEHOLDER_TRIGGER = "{{";

/** Opens the chat's `@` menu. A picked agent shows as an `@name` tile, in a
 * new chat and in an existing one: it runs as a subagent for that message. */
export const AGENT_TRIGGER = "@";

/** Messages sent before `/` hold their skill and integration mentions as
 * `@name`, so placement accepts both for them. The composer writes only
 * `MENTION_TRIGGER` for them, and `AGENT_TRIGGER` for an agent. */
const PLACEABLE_TRIGGERS: readonly string[] = [MENTION_TRIGGER, "@"];
const AGENT_TRIGGERS: readonly string[] = [AGENT_TRIGGER];

/** The triggers that can start a mention's text, the one the composer
 * writes first. */
function triggersOf(mention: MessageMention): readonly string[] {
  return mention.type === "agent" ? AGENT_TRIGGERS : PLACEABLE_TRIGGERS;
}

/** The text that a mention's tile holds in the message: `/name` or `@name`. */
export function mentionText(mention: Mention): string {
  return `${triggersOf(mention)[0]}${mention.name}`;
}

interface MentionAgentsContext {
  /** The user's pins, in order. */
  pinnedIds: readonly number[];
  /** Whether the user can add the agent: it owns it, or a share, its group
   * or the organization gives it to the user. `undefined` for a guest, and
   * while the user's agent states load or fail, so the menu keeps every
   * agent. */
  canAdd: ((agentId: number) => boolean) | undefined;
  /** Whether the user added or owns the agent. */
  addedOrOwn: (agent: MinimalAgent) => boolean;
}

/** The agents of the `@` menu, in its order: pinned, then added or own, then
 * the rest, each by name. It leaves out the agents that an admin reaches
 * only through the admin's rights, such as another user's private agent;
 * Admin → Agents still lists them. Access does not change: this is the
 * menu's list only. */
export function mentionAgents<T extends MinimalAgent>(
  agents: readonly T[],
  { pinnedIds, canAdd, addedOrOwn }: MentionAgentsContext
): T[] {
  const pinned = new Set(pinnedIds);
  const rank = (agent: T) =>
    pinned.has(agent.id) ? 0 : addedOrOwn(agent) ? 1 : 2;
  return agents
    .filter((agent) => !canAdd || canAdd(agent.id))
    .sort(
      (a, b) =>
        rank(a) - rank(b) ||
        a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
}

const WORD_OPENERS = `([{"'“‘`;

/** The `/` menu's match, ignoring case: the skills whose name, read from the
 * start of any `:` segment, starts with the query, and the integrations and
 * agents whose name, read from the start of any word, does. A plugin
 * command's last segment also matches without its `command-` prefix.
 * `/deep`, `/run` and `/onyx:deep` all find `onyx:deep-research:run`, `/rev`
 * finds `kit:command-review`, and `/cal` and `/google cal` find Google
 * Calendar. */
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
      matchesFromAnyWord(integration.name, query)
    ),
    agents: entries.agents?.filter(({ agent }) =>
      matchesFromAnyWord(agent.name, query)
    ),
  };
}

/** Whether `name`, read from the start of any of its words, starts with
 * `query`, ignoring case and repeated spaces: `data an` finds Data Analyst,
 * and `an` finds it too. */
function matchesFromAnyWord(name: string, query: string): boolean {
  const words = name.toLowerCase().split(/\s+/).filter(Boolean);
  const wanted = query.toLowerCase().replace(/\s+/g, " ").trimStart();
  return words.some((_, index) =>
    words.slice(index).join(" ").startsWith(wanted)
  );
}

/** What a mention names: a skill by its name, an integration by its id. */
export function mentionKey(mention: MessageMention): string {
  if (mention.type === "agent") return `agent:${mention.persona_id}`;
  return mention.type === "skill"
    ? `skill:${mention.name}`
    : `integration:${mention.integration_id}`;
}

/** A mention without the fields a record or a tile adds. An agent keeps its
 * name, which its tile shows. */
export function bareMention(mention: Mention): Mention;
export function bareMention(mention: MessageMention): MessageMention;
export function bareMention(mention: MessageMention): MessageMention {
  if (mention.type === "agent")
    return mention.name
      ? { type: "agent", persona_id: mention.persona_id, name: mention.name }
      : { type: "agent", persona_id: mention.persona_id };
  return mention.type === "skill"
    ? { type: "skill", name: mention.name }
    : {
        type: "integration",
        integration_id: mention.integration_id,
        name: mention.name,
      };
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

/** The distinct agents that `mentions` name. */
export function agentMentionCount(
  mentions: readonly MessageMention[] | undefined
): number {
  return new Set(
    mentions
      ?.filter((mention) => mention.type === "agent")
      .map((mention) => mention.persona_id)
  ).size;
}

/** Whether another agent fits in a message that holds `mentions`: under the
 * agent limit and under the limit of all mentions. */
export function agentMentionFits(mentions: readonly MessageMention[]): boolean {
  return (
    agentMentionCount(mentions) < MAX_AGENT_MENTIONS &&
    new Set(mentions.map(mentionKey)).size < MAX_MENTIONS_PER_MESSAGE
  );
}

/** The message for a refused agent mention, by the server's error code. */
export type AgentRejection =
  | "noAccess"
  | "projectChat"
  | "incognitoChat"
  | "tooManyAgents";
const AGENT_REJECTIONS: Record<string, AgentRejection | undefined> = {
  AGENT_ACCESS_DENIED: "noAccess",
  AGENT_IN_PROJECT_CHAT: "projectChat",
  AGENT_IN_INCOGNITO_CHAT: "incognitoChat",
  TOO_MANY_AGENT_MENTIONS: "tooManyAgents",
};

export function agentRejection(errorCode?: string): AgentRejection | null {
  return (errorCode && AGENT_REJECTIONS[errorCode]) || null;
}

/** Whether a mention has the name that its tile shows. */
function hasName(
  mention: ComposedMention
): mention is Mention & { index?: number } {
  return Boolean(mention.name);
}

function hasToken(text: string, mention: Mention, index: number): boolean {
  return (
    triggersOf(mention).includes(text.charAt(index)) &&
    text.startsWith(mention.name, index + 1)
  );
}

/** Where each mention's tile goes in `text`, in text order. A mention with
 * an `index` stays there when `text` has its `/name` (`@name` for an agent)
 * there. Any other mention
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
  const unplaced: (Mention & { index?: number })[] = [];
  for (const mention of mentions) {
    // A mention with no text to hold, such as a pending one saved without
    // its name, gets no tile.
    if (!hasName(mention)) continue;
    const named = mention;
    const length = MENTION_TRIGGER.length + named.name.length;
    if (
      named.index !== undefined &&
      hasToken(text, named, named.index) &&
      isFree(named.index, length)
    )
      placed.push({ ...bareMention(named), index: named.index });
    else unplaced.push(named);
  }
  unplaced.sort((a, b) => b.name.length - a.name.length);
  // A word start has only opening brackets or quotes between it and the
  // whitespace before it, so a URL path or an email address is not one.
  const startsWord = (at: number) => {
    let start = at;
    while (start > 0 && WORD_OPENERS.includes(text.charAt(start - 1))) start--;
    return start === 0 || /\s/.test(text.charAt(start - 1));
  };
  const recover = (mention: Mention) => {
    const triggers = triggersOf(mention);
    let firstWord: number | undefined;
    let firstToken: number | undefined;
    for (const trigger of triggers) {
      const token = trigger + mention.name;
      for (const run of prose) {
        for (
          let offset = run.text.indexOf(token);
          offset !== -1;
          offset = run.text.indexOf(token, offset + 1)
        ) {
          const at = run.start + offset;
          if (!isFree(at, token.length)) continue;
          if (startsWord(at)) {
            if (trigger === triggers[0]) return at;
            firstWord ??= at;
          }
          firstToken ??= at;
        }
      }
    }
    return firstWord ?? firstToken;
  };
  for (const mention of unplaced) {
    const index = recover(mention);
    if (index !== undefined) placed.push({ ...bareMention(mention), index });
  }
  return placed.sort((a, b) => a.index - b.index);
}

/** The skills and integrations that saved instructions name. Instructions
 * keep only their text, so their tiles come back from it. */
export function textMentions(
  text: string,
  { skills, integrations }: PickerSections
): PlacedMention[] {
  const skillNames = new Set(skills.map(({ name }) => name));
  return wordMentions(text, [
    ...skills.map(({ name }): Mention => ({ type: "skill", name })),
    // The text cannot tell a skill from an integration of the same name.
    ...integrations
      .filter(({ integration }) => !skillNames.has(integration.name))
      .map(
        ({ integration: { id, name } }): Mention => ({
          type: "integration",
          integration_id: id,
          name,
        })
      ),
  ]);
}

/** Each `/name` of `mentions` in `text` that starts a word and ends one, at
 * its place: every occurrence, as the backend keeps a pick while its name is
 * in the prompt (`scheduled_tasks/operations.py:_mentions_in_prompt`).
 * Longer names match first, so `/code` never takes the start of
 * `/code-review`. Chinese, Japanese and Korean put no space between words, so
 * their text can touch a name. Mentions that share a name take its places in order, and
 * the last one takes the rest. */
export function wordMentions(
  text: string,
  mentions: readonly ComposedMention[]
): PlacedMention[] {
  const byName = Map.groupBy(
    mentions.filter(hasName).filter((m) => m.type !== "agent"),
    (m) => m.name
  );
  const names = [...byName.keys()].sort((a, b) => b.length - a.length);
  if (!names.length) return [];
  const word = new RegExp(
    `(?<![^\\s(\\[{"'\\u0080-\\uffff])${MENTION_TRIGGER}(${names.map(escapeRegex).join("|")})` +
      `(?=$|[\\s.,;:!?)\\]}"'”’。、，．！？；：）」』】]|(?<=[!-~])[^\\x00-\\x7f])`,
    "g"
  );
  return Array.from(text.matchAll(word)).flatMap(({ 1: name = "", index }) => {
    const held = byName.get(name) ?? [];
    const mention = held.length > 1 ? held.shift() : held[0];
    return mention ? [{ ...bareMention(mention), index }] : [];
  });
}

/** The mentions a request sends: each one once, in order, without its
 * place in the text, and only the first `MAX_MENTIONS_PER_MESSAGE`. The send
 * and pending-message requests call it, so every entry path is bounded. */
export function requestMentions(
  mentions: readonly ComposedMention[]
): MessageMention[] {
  const unique = new Map<string, MessageMention>();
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
