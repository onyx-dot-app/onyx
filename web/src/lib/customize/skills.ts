import {
  CATALOG_ORDER,
  type CatalogSourceGroup,
} from "@/lib/customize/catalog";
import type { PluginSkillSummary } from "@/lib/plugins/types";
import type { Skill, SkillsList } from "@/lib/skills/types";

export type SkillGroup = Exclude<CatalogSourceGroup, "private" | "onyx">;

/** The groups of the Skills tab, in catalog order. */
export const SKILL_GROUPS = CATALOG_ORDER.filter(
  (group): group is SkillGroup => group !== "private" && group !== "onyx"
);

export type SkillStatusFilter = "all" | "on" | "off";

/** A row of the Skills page: a skill on its own, or one skill of a plugin.
 * A plugin itself has no row; it is on the Plugins page. */
export type SkillListItem =
  | { type: "skill"; skill: Skill }
  | { type: "pluginSkill"; plugin: Skill; entry: PluginSkillSummary };

type GroupedSkills = Record<SkillGroup, SkillListItem[]>;

export interface SkillListOptions {
  userId: string | null;
  /** The built-ins that chat offers (`useChatBuiltInSkillIds`). */
  chatBuiltInIds: ReadonlySet<string>;
  status: SkillStatusFilter;
  locale: string;
}

function skillGroup(skill: Skill, userId: string | null): SkillGroup {
  if (skill.source === "builtin") return "builtin";
  if (skill.marketplace?.kind === "github") return "marketplace";
  if (userId !== null && skill.owner?.id === userId) return "mine";
  if (skill.published_version_number !== null) return "organization";
  return "shared";
}

function visible(skill: Skill, chatBuiltInIds: ReadonlySet<string>): boolean {
  return skill.source === "custom"
    ? skill.member_visible
    : chatBuiltInIds.has(skill.id);
}

function matchesStatus(skill: Skill, options: SkillListOptions): boolean {
  return (
    options.status === "all" || skill.enabled === (options.status === "on")
  );
}

/** Most recently updated first, then by name. */
function compare(a: Skill, b: Skill, locale: string): number {
  return (
    (b.updated_at ?? "").localeCompare(a.updated_at ?? "") ||
    a.name.localeCompare(b.name, locale, { sensitivity: "base" })
  );
}

function itemSkill(item: SkillListItem): Skill {
  return item.type === "skill" ? item.skill : item.plugin;
}

function itemName(item: SkillListItem): string {
  return item.type === "skill" ? item.skill.name : item.entry.name;
}

/** What a search of the Skills tab matches; a plugin's skill also matches
 * its plugin's name. */
export function skillSearchText(item: SkillListItem): string {
  return item.type === "skill"
    ? `${item.skill.name} ${item.skill.description}`
    : `${item.entry.name} ${item.entry.description} ${item.plugin.name}`;
}

function visibleSkills(
  list: SkillsList,
  chatBuiltInIds: ReadonlySet<string>
): Skill[] {
  return [...list.customs, ...list.builtins].filter((skill) =>
    visible(skill, chatBuiltInIds)
  );
}

export function groupSkills(
  list: SkillsList,
  options: SkillListOptions
): GroupedSkills {
  const groups: GroupedSkills = {
    mine: [],
    plugins: [],
    marketplace: [],
    organization: [],
    shared: [],
    builtin: [],
  };
  for (const skill of visibleSkills(list, options.chatBuiltInIds)) {
    if (!matchesStatus(skill, options)) continue;
    if (skill.kind === "plugin" && skill.plugin) {
      // An installed plugin's skills are "From plugins"; the skills of one
      // to install are with the plugin's source, such as its marketplace.
      const group = skill.enabled
        ? "plugins"
        : skillGroup(skill, options.userId);
      for (const entry of skill.plugin.skills)
        groups[group].push({ type: "pluginSkill", plugin: skill, entry });
    } else
      groups[skillGroup(skill, options.userId)].push({ type: "skill", skill });
  }
  for (const group of SKILL_GROUPS)
    groups[group].sort(
      (a, b) =>
        compare(itemSkill(a), itemSkill(b), options.locale) ||
        itemName(a).localeCompare(itemName(b), options.locale)
    );
  return groups;
}
