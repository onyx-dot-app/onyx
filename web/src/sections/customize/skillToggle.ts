import type { InstallState } from "@/lib/customize/catalog";
import type { PluginEnablement } from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import type { HeaderPrimary } from "@/sections/customize/CustomizePanel";

/** The header toggle of a skill or plugin: Install when the user can turn it
 * on, Uninstall when it is on and the user can turn it off. Uninstall only
 * turns it off for the user. Any other state has no primary action: the title badge
 * or the facts say why. `labels` names the plugin on a plugin's skill, where
 * the toggle acts on the whole plugin. */
export function skillToggle(
  skill: Skill,
  state: InstallState,
  enablement: PluginEnablement,
  labels?: { onLabel: string; offLabel: string; tooltip?: string }
): HeaderPrimary | undefined {
  if (state !== "installed" && state !== "install") return undefined;
  const on = state === "installed";
  return {
    on,
    ...labels,
    pending: enablement.isPending(skill.id),
    onClick: () => void enablement.setEnabled(skill, !on),
  };
}
