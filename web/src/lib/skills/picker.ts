import type { ExternalAppType } from "@/lib/integrations/registry";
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

export interface PickerApp {
  kind: "app";
  externalAppId: number;
  name: string;
  appType: ExternalAppType;
  authenticated: boolean;
}

/** An MCP server. Kept a distinct kind from `PickerApp` rather
 * than folded in: the two are connected differently, reach the agent by
 * different channels, and the user is told which is which. */
export interface PickerMcpServer {
  kind: "mcp";
  mcpServerId: number;
  name: string;
  serverUrl: string;
  authenticated: boolean;
}

export type PickerEntry = PickerSkill | PickerApp | PickerMcpServer;

export interface PickerSections {
  skills: PickerSkill[];
  apps: PickerApp[];
  mcpServers: PickerMcpServer[];
}

export interface PickerTrigger {
  triggerIndex: number;
  /** The whole word after the trigger, through the caret to the next
   * whitespace. */
  query: string;
  /** The trigger and query split at the caret: the text a pick replaces. */
  token: CaretText;
}

// The trigger must start the caret's word, before the caret. The query runs
// from the trigger to the next whitespace, so the caret can sit inside it.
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
  if (/\s/.test(before)) return null;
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
    case "app":
      return `app:${entry.externalAppId}`;
    case "mcp":
      return `mcp:${entry.mcpServerId}`;
  }
}

// Skills, then apps, then MCP servers; must match the popover's visual render
// order so keyboard nav indices line up.
export function flattenSections(sections: PickerSections): PickerEntry[] {
  return [...sections.skills, ...sections.apps, ...sections.mcpServers];
}
