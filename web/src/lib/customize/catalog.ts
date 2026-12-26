/** The cards a section shows before its Show all. Even, so the one- or
 * two-column grid ends on a full row. */
export const SECTION_PREVIEW = 8;

/** The items on one page of a list that is not a catalog grid. */
export const LIST_PAGE_SIZE = 10;

/** The cards on one page of a section's own page and of a search. Even, so
 * the one- or two-column grid ends on a full row. */
export const CATALOG_PAGE_SIZE = 12;

/** What the user has of a skill or plugin, as the skill and plugin lists
 * read it. Integrations use their member state instead (`access.state`).
 * - "install": off, and the user can enable it.
 * - "installed": on, and the user can disable it.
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

/** Catalog cards sort by name, whatever their state. */
export function sortByName<T>(
  items: readonly T[],
  name: (item: T) => string,
  locale: string
): T[] {
  const collator = new Intl.Collator(locale, { sensitivity: "base" });
  return [...items].sort((a, b) => collator.compare(name(a), name(b)));
}
