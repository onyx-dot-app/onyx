import { sortByName, type InstallState } from "@/lib/customize/catalog";
import type { CustomizePanel } from "@/lib/customize/paths";
import { skillInstallState } from "@/lib/customize/skills";
import type { CustomSkill, Skill } from "@/lib/skills/types";

/** One plugin of the Customize pages: its row of the skill list (a custom
 * skill's id is its plugin id) and what the user has of it. */
export interface MemberPluginEntry {
  skill: CustomSkill;
  state: InstallState;
}

function isCustomSkill(skill: Skill): skill is CustomSkill {
  return skill.source === "custom";
}

/** Whether a Customize panel lists the skill: the admin panel lists every
 * plugin, the member panel only the ones members can see. */
export function panelShowsSkill(skill: Skill, panel: CustomizePanel): boolean {
  return panel === "admin" || skill.member_visible;
}

/** The plugins of the custom skills, sorted by name. */
export function memberPluginEntries(
  skills: readonly Skill[],
  locale: string
): MemberPluginEntry[] {
  return sortByName(
    skills
      .filter(isCustomSkill)
      .map((skill) => ({ skill, state: skillInstallState(skill) })),
    (entry) => entry.skill.name,
    locale
  );
}
