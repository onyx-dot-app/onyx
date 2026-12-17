import { useFormatter, useTranslations } from "next-intl";
import type { DetailFact } from "@/sections/customize/CustomizeDetailLayout";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import { skillOrigin } from "@/lib/customize/sources";
import { useMarketplaceTitle } from "@/lib/marketplaces/hooks";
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
  const sectionCopy = useTranslations("customize.catalog.sections");
  const stateCopy = useTranslations("customize.catalog.state");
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

  /** Where the skill or plugin comes from, by the catalog's names. A
   * published item names the organization or its marketplace, even for its
   * owner; one another user shared is the organization's, and the page
   * names its owner. */
  function source(skill: Skill): string {
    const origin = skillOrigin(skill);
    switch (origin.kind) {
      case "builtin":
        return sectionCopy("builtin");
      case "marketplace":
        return marketplaceTitle(origin.marketplace);
      case "library":
        return sectionCopy("organization");
      case "upload":
        return sectionCopy(
          skill.user_permission === "OWNER" ? "mine" : "organization"
        );
    }
  }

  /** The Source and Audience facts, and a Groups fact when a group has
   * access. The page names the owner, so a private item says so in words. */
  function facts(skill: Skill): DetailFact[] {
    const sourceFact = { label: sourceCopy("label"), value: source(skill) };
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
    if (skill.group_summaries.length === 0) return [sourceFact, audience];
    return [
      sourceFact,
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
