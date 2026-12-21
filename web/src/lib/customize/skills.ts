import type { PluginSkillSummary } from "@onyx-ai/shared/api";
import {
  isInstalled,
  sortByName,
  type InstallState,
} from "@/lib/customize/catalog";
import type { Skill, SkillsList } from "@/lib/skills/types";

/** A row of the Skills page with its state and shown name: a skill on its
 * own, or one skill of an installed plugin, which has its plugin's state. A
 * plugin itself has no row; it is on the Plugins page. */
export type SkillListItem = { state: InstallState; name: string } & (
  | { type: "skill"; skill: Skill }
  | { type: "pluginSkill"; plugin: Skill; entry: PluginSkillSummary }
);

/** What the user has of a skill or plugin. A required one is always on.
 * One whose current version is invalid cannot change: on, it stays on;
 * off, it is unavailable, and its page shows why. */
export function skillInstallState(
  skill: Pick<Skill, "source" | "required_for_user" | "enabled" | "can_toggle">
): InstallState {
  if (skill.source === "builtin") return "alwaysOn";
  if (skill.required_for_user) return "required";
  if (skill.enabled) return skill.can_toggle ? "installed" : "installedLocked";
  return skill.can_toggle ? "install" : "unavailable";
}

/** What a search of the Skills tab matches: the skill by its shown name
 * and its own name (a built-in's id), its plugin, its marketplace and
 * repository, its owner and its groups. */
export function skillSearchText(item: SkillListItem): string {
  const skill = item.type === "skill" ? item.skill : item.plugin;
  return [
    item.name,
    item.type === "skill" ? skill.name : "",
    item.type === "skill" ? skill.description : item.entry.description,
    item.type === "pluginSkill" ? skill.name : "",
    skill.marketplace?.kind === "github" ? skill.marketplace.name : "",
    skill.marketplace?.repository ?? "",
    skill.owner?.email ?? "",
    ...skill.group_summaries.map((summary) => summary.group_name),
  ].join("\n");
}

/** The rows of the Skills tab, by shown name (`useSkillName`): the
 * standalone skills that the member lists show, the built-ins that chat
 * offers (`useChatBuiltInSkillIds`), and the skills of the installed
 * plugins. A built-in plugin gives one row for each of its skills. */
export function listSkills(
  list: SkillsList,
  chatBuiltInIds: ReadonlySet<string>,
  skillName: (skill: Skill) => string,
  locale: string
): SkillListItem[] {
  const items: SkillListItem[] = [];
  for (const skill of list.customs) {
    if (!skill.member_visible) continue;
    const state = skillInstallState(skill);
    if (skill.kind === "plugin") {
      if (isInstalled(state))
        for (const entry of skill.plugin?.skills ?? [])
          items.push({
            type: "pluginSkill",
            plugin: skill,
            entry,
            state,
            name: entry.name,
          });
    } else items.push({ type: "skill", skill, state, name: skillName(skill) });
  }
  for (const skill of list.builtins) {
    if (!chatBuiltInIds.has(skill.id)) continue;
    const state = skillInstallState(skill);
    if (skill.kind === "plugin")
      for (const entry of skill.plugin?.skills ?? [])
        items.push({
          type: "pluginSkill",
          plugin: skill,
          entry,
          state,
          name: entry.name,
        });
    else items.push({ type: "skill", skill, state, name: skillName(skill) });
  }
  return sortByName(items, (item) => item.name, locale);
}
