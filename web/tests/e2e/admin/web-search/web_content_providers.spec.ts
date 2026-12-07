import { test, expect } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import { WEB_SEARCH_URL, findProviderCard, openProviderModal } from "./svc";

test.describe("Web Content Provider Configuration", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");

    await page.goto(WEB_SEARCH_URL);
    await page.waitForLoadState("networkidle");

    await page.waitForSelector("text=Web Crawler", { timeout: 20000 });

    console.log("[web-content-test] Page loaded successfully");
  });

  test.describe("Firecrawl Provider", () => {
    const FIRECRAWL_API_KEY = process.env.FIRECRAWL_API_KEY;

    test.skip(
      !FIRECRAWL_API_KEY,
      "FIRECRAWL_API_KEY environment variable not set"
    );

    test("should configure Firecrawl as web crawler", async ({ page }) => {
      await openProviderModal(page, "Firecrawl", "content");

      const modalDialog = page.getByRole("dialog");
      await expect(modalDialog).toBeVisible({ timeout: 10000 });
      await expect(
        page.getByText(/(Set up|Configure) Firecrawl/)
      ).toBeVisible();

      const baseUrlInput = modalDialog.locator(
        'input[placeholder^="https://"]'
      );
      await baseUrlInput.waitFor({ state: "visible", timeout: 5000 });

      const apiKeyInput = modalDialog.getByPlaceholder("API Key", {
        exact: true,
      });
      await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
      await apiKeyInput.clear();
      await apiKeyInput.fill(FIRECRAWL_API_KEY!);

      const modalConnectButton = modalDialog.getByRole("button", {
        name: /^(Connect|Update)$/,
      });
      await expect(modalConnectButton).toBeEnabled({ timeout: 5000 });
      await modalConnectButton.click();

      console.log(
        "[web-content-test] Clicked Connect, waiting for validation..."
      );

      await expect(modalDialog).not.toBeVisible({ timeout: 30000 });

      console.log(
        "[web-content-test] Modal closed, verifying Firecrawl is active..."
      );

      await page.waitForLoadState("networkidle");

      const firecrawlCard = findProviderCard(page, "Firecrawl", "content");
      await expect(
        firecrawlCard.getByRole("button", { name: "Current Crawler" })
      ).toBeVisible({ timeout: 15000 });

      console.log("[web-content-test] Firecrawl configured successfully");
    });

    test("should switch back to Onyx Web Crawler from Firecrawl", async ({
      page,
    }) => {
      const firecrawlCard = findProviderCard(page, "Firecrawl", "content");
      await firecrawlCard.waitFor({ state: "visible", timeout: 10000 });

      const connectButton = firecrawlCard.getByRole("button", {
        name: "Connect",
        exact: true,
      });
      const setDefaultButton = firecrawlCard.getByRole("button", {
        name: "Set as Default",
      });

      if (await connectButton.isVisible()) {
        await connectButton.click();

        const modalDialog = page.getByRole("dialog");
        await expect(modalDialog).toBeVisible({ timeout: 10000 });
        await expect(
          page.getByText(/(Set up|Configure) Firecrawl/)
        ).toBeVisible();

        const apiKeyInput = modalDialog.getByPlaceholder("API Key", {
          exact: true,
        });
        await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
        await apiKeyInput.clear();
        await apiKeyInput.fill(FIRECRAWL_API_KEY!);

        await modalDialog
          .getByRole("button", { name: "Connect", exact: true })
          .click();
        await expect(modalDialog).not.toBeVisible({ timeout: 60000 });
        await page.waitForLoadState("networkidle");
      } else if (await setDefaultButton.isVisible()) {
        await setDefaultButton.click();
        await page.waitForLoadState("networkidle");
      }

      const updatedFirecrawlCard = findProviderCard(
        page,
        "Firecrawl",
        "content"
      );
      await expect(
        updatedFirecrawlCard.getByRole("button", { name: "Current Crawler" })
      ).toBeVisible({ timeout: 15000 });

      console.log(
        "[web-content-test] Firecrawl configured, now switching to Onyx Web Crawler..."
      );

      const onyxCrawlerCard = findProviderCard(page, "Onyx Web Crawler");
      await onyxCrawlerCard.waitFor({ state: "visible", timeout: 10000 });

      const onyxSetDefault = onyxCrawlerCard.getByRole("button", {
        name: "Set as Default",
      });

      if (await onyxSetDefault.isVisible()) {
        await onyxSetDefault.click();
        await page.waitForLoadState("networkidle");
      }

      await expect(
        onyxCrawlerCard.getByRole("button", { name: "Current Crawler" })
      ).toBeVisible({ timeout: 15000 });

      console.log("[web-content-test] Switched back to Onyx Web Crawler");
    });
  });
});
