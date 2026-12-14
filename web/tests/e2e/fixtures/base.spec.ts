import { test } from "@tests/e2e/fixtures/base";

const HELD_URL = "http://route-cleanup.invalid/held";

// The route callback calls `route.fetch()` only after the test's context
// closes, so without the cleanup the test fails with "Test ended".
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
