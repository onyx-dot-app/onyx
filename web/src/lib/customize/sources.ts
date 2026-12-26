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

/** The origins that no one adds: every organization has them. */
export type FixedOriginKind = Exclude<SkillOrigin["kind"], "marketplace">;

/** The marketplace filter value of the rows that come from `origin`. Only
 * the id of a GitHub marketplace is read. */
export function originFilterValue(
  origin:
    | { kind: FixedOriginKind }
    | { kind: "marketplace"; marketplace: Pick<SkillMarketplace, "id"> }
): string {
  return origin.kind === "marketplace"
    ? `marketplace:${origin.marketplace.id}`
    : origin.kind;
}

/** How many of the skills each marketplace filter value keeps. */
export function originCounts(skills: readonly Skill[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const skill of skills) {
    const value = originFilterValue(skillOrigin(skill));
    counts.set(value, (counts.get(value) ?? 0) + 1);
  }
  return counts;
}

/** Whose marketplace a row is in: the organization's, or Onyx's for a
 * built-in. */
export type MarketplaceOwner = "organization" | "onyx";

const OWNERS: readonly MarketplaceOwner[] = ["organization", "onyx"];

/** A marketplace that the rows of an admin table come from. */
export interface MarketplaceFilterOption {
  value: string;
  title: string;
  /** Shown below the title in the filter list. */
  description?: string;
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

/** The marketplaces by owner, the organization's first. Beside the other
 * owner, an owner with `all` and more than one marketplace starts with a row
 * that keeps all of them. Alone, the filter's own "all" row already does. */
export function marketplaceFilterGroups(
  options: readonly MarketplaceFilterOption[],
  copy: Record<MarketplaceOwner, { title: string; all?: string }>
): SelectDivider[] {
  const owners = new Set(options.map((option) => option.owner));
  return OWNERS.flatMap((owner) => {
    const owned = options
      .filter((option) => option.owner === owner)
      .map(({ value, title, description }) => ({ value, title, description }));
    if (owned.length === 0) return [];
    const { title, all } = copy[owner];
    return [
      {
        title,
        options:
          all !== undefined && owners.size > 1 && owned.length > 1
            ? [{ value: ownerFilterValue(owner), title: all }, ...owned]
            : owned,
      },
    ];
  });
}

/** The filter value to keep as the marketplaces change: the value while the
 * filter offers it, an owner's one marketplace once its "all" row is gone,
 * else null. */
export function keptMarketplaceFilter(
  value: string | null,
  options: readonly MarketplaceFilterOption[],
  groups: readonly SelectDivider[]
): string | null {
  if (
    groups.some((group) =>
      group.options.some((option) => option.value === value)
    )
  )
    return value;
  const owned = options.filter(
    (option) => value === ownerFilterValue(option.owner)
  );
  return owned.length === 1 ? (owned[0]?.value ?? null) : null;
}
