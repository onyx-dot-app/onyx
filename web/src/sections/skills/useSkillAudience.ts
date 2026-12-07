import { useFormatter, useTranslations } from "next-intl";
import type { DetailFact } from "@/sections/customize/CustomizeDetailLayout";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";

/** The audience of a skill or plugin, as the admin table and the detail
 * pages show it. */
export function useSkillAudience() {
  const t = useTranslations("skills");
  const policyCopy = useInstallationPolicyCopy();
  const format = useFormatter();

  /** Who gets the skill or plugin: its owner, its sharing or its policy.
   * A built-in has no sharing; its policy applies. */
  function label(skill: Skill): string {
    if (skill.public_permission === null && skill.source === "custom")
      return skill.is_personal
        ? (skill.owner?.email ?? t("adminTable.private"))
        : t("adminTable.shared");
    return policyCopy.label(skill.installation_policy, {
      scope: "skill",
      policy: skill.default_installation_policy,
    });
  }

  /** The Audience fact, and a Groups fact when a group has access. The
   * page names the owner, so a private item says so in words. */
  function facts(skill: Skill): DetailFact[] {
    const audience = {
      label: t("adminTable.columns.audience"),
      value:
        skill.public_permission === null && skill.is_personal
          ? t("adminTable.private")
          : label(skill),
    };
    if (skill.group_summaries.length === 0) return [audience];
    return [
      audience,
      {
        label: t("groups.title"),
        value: format.list(
          skill.group_summaries.map((summary) =>
            summary.installation_policy === null
              ? summary.group_name
              : t("groups.entry", {
                  name: summary.group_name,
                  policy: policyCopy.label(summary.installation_policy),
                })
          )
        ),
      },
    ];
  }

  return { label, facts };
}
