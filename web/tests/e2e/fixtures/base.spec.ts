import { test, expect } from "@tests/e2e/fixtures/base";

const HELD_URL = "http://route-cleanup.invalid/held";

// The two tests run in order in one worker. A route callback that the first
// test leaves in `route.fetch()` must not fail it or the next test.
test.describe("Route cleanup between tests", () => {
  test("a test can end while a route callback waits", async ({
    page,
    context,
  }) => {
    let entered = () => {};
    const callbackEntered = new Promise<void>((resolve) => {
      entered = resolve;
    });
    const contextClosed = new Promise<void>((resolve) => {
      context.on("close", () => resolve());
    });
    await page.route(HELD_URL, async (route) => {
      entered();
      await contextClosed;
      await route.fetch();
    });
    await page.setContent(`<img src="${HELD_URL}">`, {
      waitUntil: "domcontentloaded",
    });
    await callbackEntered;
  });

  test("the next test does not get the callback's failure", async ({
    page,
  }) => {
    await page.setContent("<p>ready</p>");
    await expect(page.getByText("ready")).toBeVisible();
  });
});
