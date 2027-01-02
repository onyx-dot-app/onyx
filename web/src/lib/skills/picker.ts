import type { MemberIntegration } from "@/lib/integrations/types";
import type { CaretText } from "@/lib/contentEditable";
import type { MinimalAgent } from "@/lib/agents/types";

export interface PickerSkill {
  kind: "skill";
  name: string;
  description: string;
  /** The source's display name, when the name starts with a source prefix. */
  source?: string | null;
  /** The skill's folder in its plugin or built-in bundle. */
  path: string;
  /** The plugin of a custom skill. */
  pluginId?: string | null;
  /** The id of a built-in skill. */
  builtInSkillId?: string | null;
  /** False when some users of the organization do not have the skill. */
  forEveryone?: boolean;
}

/** A connected integration of the agent. */
export interface PickerIntegration {
  kind: "integration";
  integration: MemberIntegration;
}

export interface PickerAgent {
  kind: "agent";
  agent: MinimalAgent;
}

/** A `{{name}}` placeholder that the prompt fills in. */
export interface PickerPlaceholder {
  kind: "placeholder";
  /** The text a pick inserts, such as `{{user.name}}`. */
  token: string;
  /** With what it becomes in the caller's chat now, when known. */
  description: string;
}

export type PickerEntry =
  | PickerSkill
  | PickerIntegration
  | PickerAgent
  | PickerPlaceholder;

export interface PickerSections {
  skills: PickerSkill[];
  integrations: PickerIntegration[];
  /** Only the `@` menu offers agents. */
  agents?: PickerAgent[];
  /** Only the `{{` menu has these. */
  placeholders?: PickerPlaceholder[];
}

export interface PickerTrigger {
  triggerIndex: number;
  /** The text after the trigger, through the caret to the next whitespace.
   * Before the caret it can hold spaces, for a name of several words; the
   * session stays open across them only while the search matches. */
  query: string;
  /** The trigger and query split at the caret: the text a pick replaces. */
  token: CaretText;
}

// The trigger must start a word before the caret, on the caret's line, and a
// word must follow it at once. The query runs from the trigger to the next
// whitespace after the caret, so the caret can sit inside it.
export function detectPickerTrigger(
  text: CaretText,
  trigger: string
): PickerTrigger | null {
  const triggerIndex = text.before.lastIndexOf(trigger);
  if (
    triggerIndex === -1 ||
    (triggerIndex > 0 && !/\s/.test(text.before.charAt(triggerIndex - 1)))
  )
    return null;

  const before = text.before.slice(triggerIndex);
  if (/\n/.test(before) || /^\s/.test(before.slice(trigger.length)))
    return null;
  const after = text.after.slice(0, text.after.search(/\s|$/));

  return {
    triggerIndex,
    query: before.slice(trigger.length) + after,
    token: { before, after },
  };
}

export function pickerEntryKey(entry: PickerEntry): string {
  switch (entry.kind) {
    case "skill":
      return `skill:${entry.name}`;
    case "integration":
      return `integration:${entry.integration.id}`;
    case "agent":
      return `agent:${entry.agent.id}`;
    case "placeholder":
      return `placeholder:${entry.token}`;
  }
}

// Skills, integrations, agents, then placeholders; must match the popover's visual render
// order so keyboard nav indices line up.
export function flattenSections(sections: PickerSections): PickerEntry[] {
  return [
    ...sections.skills,
    ...sections.integrations,
    ...(sections.agents ?? []),
    ...(sections.placeholders ?? []),
  ];
}
