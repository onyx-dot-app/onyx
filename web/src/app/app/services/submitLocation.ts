import { locationKey } from "@/lib/routes";

/**
 * True when the page still shows a location that a send started from. A send
 * that fails after the user moves to a different page must not change that page.
 */
export function isStillOnLocation(
  startKeys: readonly string[],
  current: { pathname: string; search: string }
): boolean {
  return startKeys.includes(locationKey(current.pathname, current.search));
}
