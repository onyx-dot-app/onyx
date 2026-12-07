import { pluginSwitch, type MemberPluginEntry } from "@/lib/plugins/directory";
import {
  CATALOG_ORDER,
  type CatalogSourceGroup,
} from "@/lib/customize/catalog";
import type { SkillStatusFilter } from "@/lib/customize/skills";

type PluginGroup = Exclude<CatalogSourceGroup, "plugins" | "builtin" | "onyx">;

/** The groups of the Plugins tab, in catalog order. */
export const PLUGIN_GROUPS = CATALOG_ORDER.filter(
  (group): group is PluginGroup =>
    group !== "plugins" && group !== "builtin" && group !== "onyx"
);

type GroupedPlugins = Record<PluginGroup, MemberPluginEntry[]>;

interface PluginListOptions {
  userEmail: string | null;
  status: SkillStatusFilter;
  locale: string;
}

/** The user's own plugins come first, as their skills do, published or not.
 * A plugin from a marketplace always shows its marketplace. */
function pluginGroup(
  entry: MemberPluginEntry,
  userEmail: string | null
): PluginGroup {
  if (entry.section === "marketplace") return "marketplace";
  if (userEmail !== null && entry.ownerEmail === userEmail) return "mine";
  return entry.section;
}

/** What a search of the Plugins tab matches. */
export function pluginSearchText(entry: MemberPluginEntry): string {
  return [
    entry.name,
    entry.description ?? "",
    ...(entry.skill.plugin?.skills ?? []).map((skill) => skill.name),
    entry.ownerEmail ?? "",
    entry.marketplace?.name ?? "",
    ...entry.skill.group_summaries.map((summary) => summary.group_name),
  ].join(" ");
}

export function groupPlugins(
  entries: readonly MemberPluginEntry[],
  options: PluginListOptions
): GroupedPlugins {
  const groups: GroupedPlugins = {
    mine: [],
    marketplace: [],
    organization: [],
    shared: [],
    private: [],
  };
  for (const entry of entries)
    if (
      options.status === "all" ||
      pluginSwitch(entry).enabled === (options.status === "on")
    )
      groups[pluginGroup(entry, options.userEmail)].push(entry);
  return groups;
}
