import { expect, test, type Page } from "@playwright/test";
import { TalkToSalesPanel } from "@tests/e2e/pages/TalkToSalesPanel";
import { apiLogin } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

interface SalesSettings {
  playground_sales_cal_link?: string | null;
  playground_sales_email_enabled?: boolean;
}

/** A new workspace's creator, signed in, past the onboarding questions. */
async function signInAsCreator(page: Page): Promise<SalesSettings> {
  const email = `e2e-${Date.now()}@playground-e2e.com`;
  const password = "TestPassword123!";
  await new OnyxApiClient(page.request).registerUser(email, password);
  await apiLogin(page, email, password);
  await page.request.patch("/api/playground/onboarding", {
    data: { step: "done" },
  });
  return (await page.request.get("/api/settings")).json();
}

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
    const settings = await signInAsCreator(page);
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
    const settings = await signInAsCreator(page);
    test.skip(!settings.playground_sales_cal_link, "No booking link is set.");
    const sales = new TalkToSalesPanel(page);

    await sales.goto();
    await sales.open();
    await sales.bookCall.click();

    await expect(sales.calendar).toBeVisible({ timeout: 60000 });
  });

  test("a link with talk-to-sales opens the panel on any page", async ({
    page,
  }) => {
    await signInAsCreator(page);
    const sales = new TalkToSalesPanel(page);

    await sales.goto("/admin/connectors?talk-to-sales=deep-link");

    await expect(sales.panel).toBeVisible();
    await expect(page).toHaveURL(/\/admin\/connectors$/);
  });
});
