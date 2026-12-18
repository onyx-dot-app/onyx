import type { Placement } from "@/lib/customize/placement";
import type { PluginEnablement } from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import type { HeaderPrimaryAction } from "@/sections/customize/CustomizePanel";

/** The header toggle of a skill or plugin, as its row's place gives it:
 * Enable when the user can turn it on, Disable when it is on and the user
 * can turn it off. Disable only turns it off for the user. Any other place
 * has no primary action: the title badge or the facts say why. `labels`
 * names the plugin on a plugin's skill, where the toggle acts on the whole
 * plugin. */
export function skillToggle(
  skill: Skill,
  placement: Placement | null,
  enablement: PluginEnablement,
  labels?: { onLabel: string; offLabel: string; tooltip?: string }
): HeaderPrimaryAction | undefined {
  if (!placement) return undefined;
  const on = placement.removable;
  if (!on && placement.primary !== "enable") return undefined;
  return {
    on,
    ...labels,
    pending: enablement.isPending(skill.id),
    onClick: () => void enablement.setEnabled(skill, !on),
  };
}
