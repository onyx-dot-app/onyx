import type { SelectDivider } from "@opal/components";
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

/** Whose marketplace a row is in: the organization's, or Onyx's for a
 * built-in. */
export type MarketplaceOwner = "organization" | "onyx";

const OWNERS: readonly MarketplaceOwner[] = ["organization", "onyx"];

/** A marketplace that the rows of an admin table come from. */
export interface MarketplaceFilterOption {
  value: string;
  title: string;
  owner: MarketplaceOwner;
}

/** The filter value that keeps every marketplace of an owner. */
export function ownerFilterValue(owner: MarketplaceOwner): string {
  return `owner:${owner}`;
}

/** Whether a row from `option` passes the filter. Null keeps every row. */
export function matchesMarketplaceFilter(
  option: MarketplaceFilterOption,
  value: string | null
): boolean {
  return (
    value === null ||
    value === option.value ||
    value === ownerFilterValue(option.owner)
  );
}

/** The marketplaces by owner, the organization's first. With both owners, an
 * owner with more than one marketplace starts with a row that keeps all of
 * them. With one owner, the filter's own "all" row already does. */
export function marketplaceFilterGroups(
  options: readonly MarketplaceFilterOption[],
  copy: Record<MarketplaceOwner, { title: string; all: string }>
): SelectDivider[] {
  const owners = new Set(options.map((option) => option.owner));
  return OWNERS.flatMap((owner) => {
    const owned = options
      .filter((option) => option.owner === owner)
      .map(({ value, title }) => ({ value, title }));
    if (owned.length === 0) return [];
    return [
      {
        title: copy[owner].title,
        options:
          owners.size > 1 && owned.length > 1
            ? [
                { value: ownerFilterValue(owner), title: copy[owner].all },
                ...owned,
              ]
            : owned,
      },
    ];
  });
}
