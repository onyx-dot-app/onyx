import { useFormatter, useTranslations } from "next-intl";
import type { DetailFact } from "@/sections/customize/CustomizeDetailLayout";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import { skillSource } from "@/lib/customize/placement";
import { useMarketplaceTitle } from "@/lib/marketplaces/hooks";
import { useSourceText } from "@/sections/customize/PlacementRow";
import { hiddenFromOrganization } from "@/lib/skills/sharing";
import type { Skill } from "@/lib/skills/types";

/** Who a skill or plugin reaches, as the admin tables filter by it. */
export const AUDIENCE_KINDS = [
  "everyone",
  "specific",
  "creator",
  "none",
] as const;
export type AudienceKind = (typeof AUDIENCE_KINDS)[number];

export function isAudienceKind(value: string): value is AudienceKind {
  return AUDIENCE_KINDS.some((kind) => kind === value);
}

export function audienceKind(skill: Skill): AudienceKind {
  if (skill.source === "builtin")
    return skill.is_available === false ? "none" : "everyone";
  if (skill.public_permission === null)
    return skill.is_personal ? "creator" : "specific";
  return hiddenFromOrganization(
    skill.installation_policy,
    skill.default_installation_policy
  )
    ? "none"
    : "everyone";
}

/** The audience of a skill or plugin, as the admin table and the detail
 * pages show it. */
export function useSkillAudience() {
  const t = useTranslations("skills");
  const policyCopy = useInstallationPolicyCopy();
  const format = useFormatter();
  const sourceCopy = useTranslations("customize.detail.source");
  const stateCopy = useTranslations("customize.catalog.state");
  const sourceText = useSourceText();
  const marketplaceTitle = useMarketplaceTitle();

  /** Who gets the skill or plugin: its owner, its sharing or its policy.
   * Every user gets an available built-in, and no one turns it off. */
  function label(skill: Skill): string {
    if (skill.source === "builtin")
      return policyCopy.label(
        skill.is_available === false ? "NOT_AVAILABLE" : "REQUIRED"
      );
    if (skill.public_permission === null)
      return skill.is_personal
        ? (skill.owner?.email ?? t("adminTable.private"))
        : t("adminTable.shared");
    return policyCopy.label(skill.installation_policy, {
      scope: "skill",
      policy: skill.default_installation_policy,
    });
  }

  /** Where the skill or plugin comes from, in the words of its row; a
   * marketplace by its title, which tells a personal one from the
   * company's. */
  function source(skill: Skill): string {
    const placed = skillSource(skill);
    return placed.kind === "marketplace"
      ? marketplaceTitle(placed)
      : sourceText(placed);
  }

  /** The Source and Audience facts, and a Groups fact when a group has
   * access. The page names the owner, so a private item says so in words.
   * A plain Required audience repeats the Required badge beside the title,
   * so it is left out. With `ownerInHeader`, a Source that only repeats the
   * header's "by <owner>" is left out too; a marketplace still shows. */
  function facts(
    skill: Skill,
    { ownerInHeader = false }: { ownerInHeader?: boolean } = {}
  ): DetailFact[] {
    const sourceFact = { label: sourceCopy("label"), value: source(skill) };
    const repeatsOwner =
      ownerInHeader &&
      skill.source !== "builtin" &&
      skillSource(skill).kind !== "marketplace";
    const sourceFacts = repeatsOwner ? [] : [sourceFact];
    if (skill.source === "builtin")
      return [
        sourceFact,
        {
          label: sourceCopy("status"),
          // An unavailable built-in shows the server's reason.
          value:
            skill.is_available === false && skill.unavailable_reason
              ? skill.unavailable_reason
              : stateCopy("alwaysOn"),
        },
      ];
    const audience = {
      label: t("adminTable.columns.audience"),
      value:
        skill.public_permission === null && skill.is_personal
          ? t("adminTable.private")
          : label(skill),
    };
    // Has errors takes the Required badge's place, so the audience stays.
    if (skill.group_summaries.length === 0)
      return skill.is_valid !== false &&
        skill.required_for_user &&
        skill.public_permission !== null &&
        skill.installation_policy === "REQUIRED"
        ? sourceFacts
        : [...sourceFacts, audience];
    return [
      ...sourceFacts,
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
