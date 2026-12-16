import { sortByName, type InstallState } from "@/lib/customize/catalog";
import type { CustomizePanel } from "@/lib/customize/paths";
import { skillInstallState } from "@/lib/customize/skills";
import type { CustomSkill, Skill, SkillsList } from "@/lib/skills/types";

/** One plugin of the Customize pages: its row of the skill list (a skill's
 * id is its plugin id) and what the user has of it. */
export interface MemberPluginEntry {
  skill: Skill;
  state: InstallState;
}

export function isCustomSkill(skill: Skill): skill is CustomSkill {
  return skill.source === "custom";
}

/** Whether a Customize panel lists the skill: the admin panel lists every
 * plugin, the member panel only the ones members can see and use. */
export function panelShowsSkill(skill: Skill, panel: CustomizePanel): boolean {
  return (
    panel === "admin" || (skill.member_visible && skill.is_available !== false)
  );
}

/** The skills that a panel's plugin pages read: its custom skills and the
 * built-in plugins. A built-in of one skill is on the Skills page only. */
export function panelPluginSkills(
  list: SkillsList | undefined,
  panel: CustomizePanel
): Skill[] {
  return [
    ...(list?.customs ?? []),
    ...(list?.builtins ?? []).filter((skill) => skill.kind === "plugin"),
  ].filter((skill) => panelShowsSkill(skill, panel));
}

/** The plugins of the skills, sorted by name. */
export function memberPluginEntries(
  skills: readonly Skill[],
  locale: string
): MemberPluginEntry[] {
  return sortByName(
    skills.map((skill) => ({ skill, state: skillInstallState(skill) })),
    (entry) => entry.skill.name,
    locale
  );
}
