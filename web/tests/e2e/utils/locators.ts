import type { Locator } from "@playwright/test";

/**
 * The matches of `locator` that show on screen. Cards and banners repeat
 * their text in a screen-reader-only live region (`sr-only`), so a text
 * locator would otherwise match twice.
 */
export function onScreen(locator: Locator): Locator {
  return locator.locator(
    "xpath=self::*[not(ancestor-or-self::*[contains(concat(' ', normalize-space(@class), ' '), ' sr-only ')])]"
  );
}
