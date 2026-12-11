/**
 * The Playwright `test` for every spec and fixture under `tests/e2e/`. Import
 * `test` from here, not from `@playwright/test`.
 */

// oxlint-disable-next-line no-restricted-imports -- this file is the one that wraps Playwright's `test`
import { test as base } from "@playwright/test";

export { expect } from "@playwright/test";
// oxlint-disable-next-line no-restricted-imports -- re-exports the types, not `test`
export type * from "@playwright/test";

export const test = base.extend({
  // A route callback that is still in `route.fetch()` when the context closes
  // fails with "Test ended", and Playwright reports that failure in the next
  // test of the worker.
  context: async ({ context }, use) => {
    await use(context);
    await Promise.all([
      context.unrouteAll({ behavior: "ignoreErrors" }),
      ...context
        .pages()
        .map((page) => page.unrouteAll({ behavior: "ignoreErrors" })),
    ]);
  },
});
