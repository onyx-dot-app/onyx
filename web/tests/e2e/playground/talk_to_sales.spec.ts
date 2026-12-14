import { expect, test } from "@tests/e2e/fixtures/base";
import { TalkToSalesPanel } from "@tests/e2e/pages/TalkToSalesPanel";
import { signInAsPlaygroundCreator } from "@tests/e2e/utils/playground";

// Needs a playground deployment (IS_PLAYGROUND, MULTI_TENANT), a trial end
// from the control plane, and PLAYGROUND_SALES_EMAIL with a mail sender.
test.describe("Playground Talk to sales @playground", () => {
  test.skip(
    process.env.PLAYGROUND_E2E !== "1",
    "Set PLAYGROUND_E2E=1 against a playground deployment."
  );

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
  });

  test("an admin sees the days left and asks sales by email", async ({
    page,
  }) => {
    const { settings } = await signInAsPlaygroundCreator(page);
    test.skip(
      !settings.playground_sales_email_enabled,
      "Set PLAYGROUND_SALES_EMAIL and a mail sender."
    );
    const sales = new TalkToSalesPanel(page);

    await sales.goto();
    await expect(sales.daysLeft).toBeVisible();
    await sales.open();
    await sales.askSales("How would Onyx connect to our SharePoint?");
  });

  test("the booking page opens inside the panel", async ({ page }) => {
    const { settings } = await signInAsPlaygroundCreator(page);
    test.skip(!settings.playground_sales_cal_link, "No booking link is set.");
    const sales = new TalkToSalesPanel(page);

    await sales.goto();
    await sales.open();
    await sales.openBookingPage();

    await expect(sales.calendar).toBeVisible();
  });

  test("a link with talk-to-sales opens the panel on any page", async ({
    page,
  }) => {
    await signInAsPlaygroundCreator(page);
    const sales = new TalkToSalesPanel(page);

    await sales.goto("/admin/connectors?talk-to-sales=deep-link");

    await expect(sales.panel).toBeVisible();
    await expect(page).toHaveURL(/\/admin\/connectors$/);
  });
});
