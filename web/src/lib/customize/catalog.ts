/** The order of the catalog sources on the Skills, Plugins and Integrations
 * tabs, and of the groups in the installed view and the sidebar of Skills
 * and Plugins (the installed view of Integrations groups by kind). In the
 * catalog, "marketplace" is one source per marketplace, and "onyx" holds the
 * integrations built into Onyx. "plugins" and "builtin" hold only installed
 * items (an installed plugin's skills, and built-ins, which are always on),
 * so they are never catalog sources. */
export const CATALOG_ORDER = [
  "organization",
  "shared",
  "mine",
  "plugins",
  "marketplace",
  "private",
  "builtin",
  "onyx",
] as const;

export type CatalogSourceGroup = (typeof CATALOG_ORDER)[number];

/** Items under one title: a catalog source or a group of installed items.
 * `key` identifies it, as a group name or `marketplace:<id>`; `title` is
 * only shown. */
export interface CatalogGroup<T> {
  key: string;
  title: string;
  items: T[];
}

/** The items whose search text holds the query, in their order; all of them
 * for a blank query. The Customize tabs group their lists once per change of
 * the data and search the groups on each change of the query. */
export function searchItems<T>(
  items: readonly T[],
  query: string,
  locale: string,
  text: (item: T) => string
): readonly T[] {
  const search = query.trim().toLocaleLowerCase(locale);
  return search === ""
    ? items
    : items.filter((item) =>
        text(item).toLocaleLowerCase(locale).includes(search)
      );
}
