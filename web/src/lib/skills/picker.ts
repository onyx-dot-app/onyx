import type { MemberIntegration } from "@/lib/integrations/types";
import type { CaretText } from "@/lib/contentEditable";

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
}

/** A connected integration of the agent. */
export interface PickerIntegration {
  kind: "integration";
  integration: MemberIntegration;
}

export type PickerEntry = PickerSkill | PickerIntegration;

export interface PickerSections {
  skills: PickerSkill[];
  integrations: PickerIntegration[];
}

export interface PickerTrigger {
  triggerIndex: number;
  /** The whole word after the trigger, through the caret to the next
   * whitespace. */
  query: string;
  /** The trigger and query split at the caret: the text a pick replaces. */
  token: CaretText;
}

/** The longest query with spaces (`detectPickerTrigger`'s `spaces`). */
const MAX_SPACED_QUERY = 60;

// The trigger must start the caret's word, before the caret. The query runs
// from the trigger to the next whitespace, so the caret can sit inside it.
// With `spaces`, the query can hold single spaces up to the caret, as a name
// can; a line break or two spaces in a row end it.
export function detectPickerTrigger(
  text: CaretText,
  trigger: string,
  { spaces = false }: { spaces?: boolean } = {}
): PickerTrigger | null {
  const triggerIndex = text.before.lastIndexOf(trigger);
  if (
    triggerIndex === -1 ||
    (triggerIndex > 0 && !/\s/.test(text.before.charAt(triggerIndex - 1)))
  )
    return null;

  const before = text.before.slice(triggerIndex);
  if (
    spaces
      ? /[^\S ]| {2}/.test(before) ||
        before.length > trigger.length + MAX_SPACED_QUERY
      : /\s/.test(before)
  )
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
  }
}

// Skills, then integrations; must match the popover's visual render order so
// keyboard nav indices line up.
export function flattenSections(sections: PickerSections): PickerEntry[] {
  return [...sections.skills, ...sections.integrations];
}
