import type { MemberPluginEntry } from "@/lib/plugins/directory";

/** What a search of the Plugins tab matches: the plugin, its skills' names
 * and descriptions, its owner, its marketplace and repository, and its
 * groups. */
export function pluginSearchText({
  skill,
}: Pick<MemberPluginEntry, "skill">): string {
  return [
    skill.name,
    skill.description,
    ...(skill.plugin?.skills ?? []).flatMap((entry) => [
      entry.name,
      entry.description,
    ]),
    skill.owner?.email ?? "",
    skill.marketplace?.kind === "github" ? skill.marketplace.name : "",
    skill.marketplace?.repository ?? "",
    ...skill.group_summaries.map((summary) => summary.group_name),
  ].join("\n");
}
