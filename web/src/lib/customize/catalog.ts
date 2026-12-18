import type { SkillMarketplace } from "@/lib/marketplaces/types";

/** Who an item of the Skills, Integrations or Plugins catalog comes from.
 * "organization" is what the organization's library or its people give the
 * user; "plugins" holds the skills of the user's installed plugins;
 * "builtin" holds what Onyx provides. */
export type Category = "mine" | "organization" | "plugins" | "builtin";

/** The sections of Discover, in order. */
const CATEGORIES: readonly Category[] = [
  "mine",
  "organization",
  "plugins",
  "builtin",
];

/** The filter row of a catalog: Discover, which is everything the user did
 * not create, or only what the user created. */
export type CatalogFilter = "discover" | "mine";

/** The cards a section of Discover shows before its "Show all". Even, so the
 * one- or two-column grid ends on a full row. */
export const SECTION_PREVIEW = 8;

/** The items on one page of a list that is not a catalog grid. */
export const LIST_PAGE_SIZE = 10;

/** The cards on one page of a section that Show all opened, of a search and
 * of Created by you. Even, so the one- or two-column grid ends on a full row. */
export const CATALOG_PAGE_SIZE = 12;

/** Where a card sits on Discover: a category, or a marketplace that the
 * organization added, which gets a section of its own. */
export type SectionKey =
  | { category: Category }
  | { marketplace: SkillMarketplace };

export interface CatalogSection<T> {
  key: SectionKey;
  /** Stable across renders: the category, or the marketplace's id. */
  id: string;
  items: T[];
}

/** Marketplaces follow the organization's section, by name. */
function sectionRank(key: SectionKey): number {
  return "category" in key
    ? CATEGORIES.indexOf(key.category)
    : CATEGORIES.indexOf("organization") + 0.5;
}

/** A section's id: its category, or its marketplace's id. */
export function sectionId(key: SectionKey): string {
  return "category" in key ? key.category : `marketplace:${key.marketplace.id}`;
}

/** The items by section, in `CATEGORIES` order with the marketplaces after
 * "organization", keeping the items' order within a section. Sections with no
 * items are left out. */
export function groupBySection<T>(
  items: readonly T[],
  sectionOf: (item: T) => SectionKey,
  locale: string
): CatalogSection<T>[] {
  const byId = new Map<string, CatalogSection<T>>();
  for (const item of items) {
    const key = sectionOf(item);
    const id = sectionId(key);
    const section = byId.get(id);
    if (section) section.items.push(item);
    else byId.set(id, { key, id, items: [item] });
  }
  return [...byId.values()].sort(
    (a, b) =>
      sectionRank(a.key) - sectionRank(b.key) ||
      ("marketplace" in a.key && "marketplace" in b.key
        ? a.key.marketplace.name.localeCompare(b.key.marketplace.name, locale, {
            sensitivity: "base",
          })
        : 0)
  );
}

/** What the user has of a skill or plugin, as its card and page show it.
 * Integrations use their member state instead (`access.state`).
 * - "install": the one action.
 * - "installed": on, and the user can uninstall it.
 * - "installedLocked": on, and the user cannot turn it off.
 * - "required": on, as the install setting requires.
 * - "alwaysOn": built into Onyx.
 * - "unavailable": no action; its page says why. */
export type InstallState =
  | "install"
  | "installed"
  | "installedLocked"
  | "required"
  | "alwaysOn"
  | "unavailable";

/** The item is on for the user and works. */
export function isInstalled(state: InstallState): boolean {
  return (
    state === "installed" ||
    state === "installedLocked" ||
    state === "required" ||
    state === "alwaysOn"
  );
}

/** The items that match every whitespace-separated term of the query; each
 * term can match any part of the item's search text, so "tools acme" finds
 * a "tools" plugin from an "acme" repository. All of them for a blank
 * query. */
export function searchItems<T>(
  items: readonly T[],
  query: string,
  locale: string,
  text: (item: T) => string
): readonly T[] {
  const terms = query
    .trim()
    .toLocaleLowerCase(locale)
    .split(/\s+/)
    .filter(Boolean);
  return terms.length === 0
    ? items
    : items.filter((item) => {
        const haystack = text(item).toLocaleLowerCase(locale);
        return terms.every((term) => haystack.includes(term));
      });
}

/** Catalog cards and the sidebar sort by name, whatever their state. */
export function sortByName<T>(
  items: readonly T[],
  name: (item: T) => string,
  locale: string
): T[] {
  const collator = new Intl.Collator(locale, { sensitivity: "base" });
  return [...items].sort((a, b) => collator.compare(name(a), name(b)));
}
