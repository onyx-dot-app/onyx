import type { SkillMarketplace } from "@/lib/marketplaces/types";
import type { Skill } from "@/lib/skills/types";

/** Where a skill or plugin comes from: Onyx, the Organization library, a
 * GitHub marketplace (company or personal), or a user's upload. */
export type SkillOrigin =
  | { kind: "builtin" }
  | { kind: "library" }
  | { kind: "marketplace"; marketplace: SkillMarketplace }
  | { kind: "upload" };

export function skillOrigin(skill: Skill): SkillOrigin {
  const { marketplace } = skill;
  if (skill.source === "builtin") return { kind: "builtin" };
  if (marketplace?.kind === "organization_library") return { kind: "library" };
  if (marketplace?.kind === "github")
    return { kind: "marketplace", marketplace };
  return { kind: "upload" };
}
