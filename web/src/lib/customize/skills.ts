import {
  isInstalled,
  sortByName,
  type InstallState,
  type SectionKey,
} from "@/lib/customize/catalog";
import { skillOrigin } from "@/lib/customize/sources";
import type { PluginSkillSummary } from "@/lib/plugins/types";
import type { Skill, SkillsList } from "@/lib/skills/types";

/** A row of the Skills page with its state and shown name: a skill on its
 * own, or one skill of an installed plugin, which has its plugin's state. A
 * plugin itself has no row; it is on the Plugins page. */
export type SkillListItem = { state: InstallState; name: string } & (
  | { type: "skill"; skill: Skill }
  | { type: "pluginSkill"; plugin: Skill; entry: PluginSkillSummary }
);

/** The section of a skill or plugin card: the user's own; each marketplace
 * the organization added; anything else, from the organization's library or
 * shared by its people, is the organization's. */
export function skillSection(skill: Skill): SectionKey {
  const origin = skillOrigin(skill);
  if (origin.kind === "builtin") return { category: "builtin" };
  if (skill.user_permission === "OWNER") return { category: "mine" };
  if (origin.kind === "marketplace" && !origin.marketplace.personal)
    return { marketplace: origin.marketplace };
  return { category: "organization" };
}

/** What the user has of a skill or plugin. A required one is always on.
 * One whose current version is invalid cannot change: on, it stays on;
 * off, it is unavailable. */
export function skillInstallState(
  skill: Pick<Skill, "source" | "required_for_user" | "enabled" | "can_toggle">
): InstallState {
  if (skill.source === "builtin") return "alwaysOn";
  if (skill.required_for_user) return "required";
  if (skill.enabled) return skill.can_toggle ? "installed" : "installedLocked";
  return skill.can_toggle ? "install" : "unavailable";
}

/** The catalogs show a skill or plugin that the user can act on, and the
 * user's own always. */
export function catalogShows(skill: Skill, state: InstallState): boolean {
  return state !== "unavailable" || skill.user_permission === "OWNER";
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
    } else if (catalogShows(skill, state))
      items.push({ type: "skill", skill, state, name: skillName(skill) });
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

/** The standalone skills that the user has, by shown name. The installed
 * plugins' skills come with their plugins. */
export function installedSkills(
  list: SkillsList,
  chatBuiltInIds: ReadonlySet<string>,
  skillName: (skill: Skill) => string,
  locale: string
): Extract<SkillListItem, { type: "skill" }>[] {
  return listSkills(list, chatBuiltInIds, skillName, locale).flatMap((item) =>
    item.type === "skill" && isInstalled(item.state) ? [item] : []
  );
}
