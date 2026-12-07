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
