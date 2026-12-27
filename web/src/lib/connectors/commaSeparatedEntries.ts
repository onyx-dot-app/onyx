// A comma followed by a scheme such as "https://", a glob like "*://", or the
// end of the entry.
const COMMA_BEFORE_URL = /,+(?=\s*(?:[^\s,/]*:\/\/|$))/;

function splitEntries(entries: string[], separator: RegExp): string[] {
  return entries.flatMap((entry) => {
    if (!separator.test(entry)) return [entry];
    const parts = entry
      .split(separator)
      .map((part) => part.trim())
      .filter(Boolean);
    // An entry of only commas stays, so it fails like a blank entry instead
    // of leaving an empty list, which can mean "everything".
    return parts.length ? parts : [entry];
  });
}

/**
 * A list field's entries, each split at its commas, so admins can paste
 * several values into one input. Only for fields whose values never contain
 * a comma, such as IDs and email addresses. Entries without a comma stay as
 * entered.
 */
export function splitAtCommas(entries: string[]): string[] {
  return splitEntries(entries, /,/);
}

/**
 * As `splitAtCommas`, but only at a comma that starts a new URL, because a
 * site or folder URL can contain a comma.
 */
export function splitAtCommasBeforeUrls(entries: string[]): string[] {
  return splitEntries(entries, COMMA_BEFORE_URL);
}
