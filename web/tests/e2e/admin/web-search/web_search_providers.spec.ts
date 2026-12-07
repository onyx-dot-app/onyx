import { test, expect } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import { WEB_SEARCH_URL, findProviderCard, openProviderModal } from "./svc";

test.describe("Web Search Provider Configuration", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");

    await page.goto(WEB_SEARCH_URL);
    await page.waitForLoadState("networkidle");

    await page.waitForSelector("text=Search Engine", { timeout: 20000 });

    console.log("[web-search-test] Page loaded successfully");
  });

  test.describe("Exa Provider", () => {
    const EXA_API_KEY = process.env.EXA_API_KEY;

    test.skip(!EXA_API_KEY, "EXA_API_KEY environment variable not set");

    test.skip("should configure Exa as web search provider", async ({
      page,
    }) => {
      await openProviderModal(page, "Exa");

      const modalDialog = page.getByRole("dialog", { name: /set up exa/i });
      await expect(modalDialog).toBeVisible({ timeout: 10000 });

      const apiKeyInput = modalDialog.getByLabel(/api key/i);
      await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
      await apiKeyInput.clear();
      await apiKeyInput.fill(EXA_API_KEY!);

      const modalConnectButton = modalDialog.getByRole("button", {
        name: "Connect",
        exact: true,
      });
      await expect(modalConnectButton).toBeEnabled({ timeout: 5000 });
      await modalConnectButton.click();

      console.log(
        "[web-search-test] Clicked Connect, waiting for validation..."
      );

      await expect(modalDialog).not.toBeVisible({ timeout: 30000 });

      console.log(
        "[web-search-test] Modal closed, verifying provider is active..."
      );

      await page.waitForLoadState("networkidle");

      const exaCard = findProviderCard(page, "Exa");
      await expect(
        exaCard.getByRole("button", { name: "Current Default" })
      ).toBeVisible({ timeout: 15000 });

      console.log("[web-search-test] Exa provider configured successfully");
    });
  });

  test.describe("Google PSE Provider", () => {
    const GOOGLE_PSE_API_KEY = process.env.GOOGLE_PSE_API_KEY;
    const GOOGLE_PSE_SEARCH_ENGINE_ID = process.env.GOOGLE_PSE_SEARCH_ENGINE_ID;

    test.skip(
      !GOOGLE_PSE_API_KEY || !GOOGLE_PSE_SEARCH_ENGINE_ID,
      "GOOGLE_PSE_API_KEY or GOOGLE_PSE_SEARCH_ENGINE_ID environment variable not set"
    );

    test("should configure Google PSE as web search provider", async ({
      page,
    }) => {
      await openProviderModal(page, "Google PSE");

      const modalDialog = page.getByRole("dialog", {
        name: /set up google pse/i,
      });
      await expect(modalDialog).toBeVisible({ timeout: 10000 });

      const searchEngineIdInput = page.locator(
        'input[placeholder="Enter search engine ID"]'
      );
      await searchEngineIdInput.waitFor({ state: "visible", timeout: 5000 });
      await searchEngineIdInput.fill(GOOGLE_PSE_SEARCH_ENGINE_ID!);

      const apiKeyInput = modalDialog.getByLabel(/api key/i);
      await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
      await apiKeyInput.fill(GOOGLE_PSE_API_KEY!);

      const modalConnectButton = modalDialog.getByRole("button", {
        name: "Connect",
        exact: true,
      });
      await expect(modalConnectButton).toBeEnabled({ timeout: 5000 });
      await modalConnectButton.click();

      console.log(
        "[web-search-test] Clicked Connect for Google PSE, waiting for validation..."
      );

      await expect(modalDialog).not.toBeVisible({ timeout: 30000 });

      console.log(
        "[web-search-test] Modal closed, verifying Google PSE is active..."
      );

      await page.waitForLoadState("networkidle");

      const googleCard = findProviderCard(page, "Google PSE");
      await expect(
        googleCard.getByRole("button", { name: "Current Default" })
      ).toBeVisible({ timeout: 15000 });

      console.log(
        "[web-search-test] Google PSE provider configured successfully"
      );
    });

    test("should reconnect with stored API key using update key button", async ({
      page,
    }) => {
      const googleCard = findProviderCard(page, "Google PSE");
      await googleCard.waitFor({ state: "visible", timeout: 10000 });

      const connectButton = googleCard.getByRole("button", { name: "Connect" });

      if (await connectButton.isVisible()) {
        await connectButton.click();
        const setupDialog = page.getByRole("dialog", {
          name: /set up google pse/i,
        });
        await expect(setupDialog).toBeVisible({ timeout: 10000 });

        const searchEngineIdInput = page.locator(
          'input[placeholder="Enter search engine ID"]'
        );
        await searchEngineIdInput.waitFor({ state: "visible", timeout: 5000 });
        await searchEngineIdInput.fill(GOOGLE_PSE_SEARCH_ENGINE_ID!);

        const apiKeyInput = setupDialog.getByLabel(/api key/i);
        await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
        await apiKeyInput.fill(GOOGLE_PSE_API_KEY!);

        await setupDialog
          .getByRole("button", { name: "Connect", exact: true })
          .click();
        await expect(setupDialog).not.toBeVisible({ timeout: 30000 });
        await page.waitForLoadState("networkidle");
      }

      console.log(
        "[web-search-test] Google PSE configured, now testing update key button..."
      );

      const updatedGoogleCard = findProviderCard(page, "Google PSE");
      const editButton = updatedGoogleCard.getByRole("button", {
        name: /^Edit /,
      });
      await expect(editButton).toBeVisible({ timeout: 10000 });
      await editButton.click();

      const modalDialog = page.getByRole("dialog", {
        name: /set up google pse/i,
      });
      await expect(modalDialog).toBeVisible({ timeout: 10000 });

      const apiKeyInput = modalDialog.getByLabel(/api key/i);
      await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
      await expect(apiKeyInput).toHaveValue("");
      await expect(
        modalDialog
          .locator(".opal-input")
          .filter({ has: page.getByLabel(/api key/i) })
      ).toContainText(/\*{2,}|•|\.\.\./);

      const modalConnectButton = modalDialog.getByRole("button", {
        name: "Connect",
        exact: true,
      });
      await expect(modalConnectButton).toBeEnabled({ timeout: 5000 });
      await modalConnectButton.click();

      console.log(
        "[web-search-test] Clicked Connect with stored key, waiting for success..."
      );

      await expect(modalDialog).not.toBeVisible({ timeout: 30000 });

      console.log(
        "[web-search-test] Modal closed, verifying Google PSE is still active..."
      );

      await page.waitForLoadState("networkidle");

      const finalGoogleCard = findProviderCard(page, "Google PSE");
      await expect(
        finalGoogleCard.getByRole("button", { name: "Current Default" })
      ).toBeVisible({ timeout: 15000 });

      console.log(
        "[web-search-test] Successfully reconnected with stored API key"
      );
    });

    test("should fail when changing search engine ID with stored API key", async ({
      page,
    }) => {
      const googleCard = findProviderCard(page, "Google PSE");
      await googleCard.waitFor({ state: "visible", timeout: 10000 });

      const connectButton = googleCard.getByRole("button", { name: "Connect" });

      if (await connectButton.isVisible()) {
        await connectButton.click();
        const setupDialog = page.getByRole("dialog", {
          name: /set up google pse/i,
        });
        await expect(setupDialog).toBeVisible({ timeout: 10000 });

        const searchEngineIdInput = page.locator(
          'input[placeholder="Enter search engine ID"]'
        );
        await searchEngineIdInput.waitFor({ state: "visible", timeout: 5000 });
        await searchEngineIdInput.fill(GOOGLE_PSE_SEARCH_ENGINE_ID!);

        const apiKeyInput = setupDialog.getByLabel(/api key/i);
        await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
        await apiKeyInput.fill(GOOGLE_PSE_API_KEY!);

        await setupDialog
          .getByRole("button", { name: "Connect", exact: true })
          .click();
        await expect(setupDialog).not.toBeVisible({ timeout: 30000 });
        await page.waitForLoadState("networkidle");
      }

      console.log(
        "[web-search-test] Google PSE configured, now testing invalid search engine ID change..."
      );

      const updatedGoogleCard = findProviderCard(page, "Google PSE");
      const editButton = updatedGoogleCard.getByRole("button", {
        name: /^Edit /,
      });
      await expect(editButton).toBeVisible({ timeout: 10000 });
      await editButton.click();

      const modalDialog = page.getByRole("dialog", {
        name: /set up google pse/i,
      });
      await expect(modalDialog).toBeVisible({ timeout: 10000 });

      const searchEngineIdInput = page.locator(
        'input[placeholder="Enter search engine ID"]'
      );
      await searchEngineIdInput.waitFor({ state: "visible", timeout: 5000 });
      await searchEngineIdInput.clear();
      await searchEngineIdInput.fill("invalid-search-engine-id");

      const apiKeyInput = modalDialog.getByLabel(/api key/i);
      await expect(apiKeyInput).toHaveValue("");

      const modalConnectButton = modalDialog.getByRole("button", {
        name: "Connect",
        exact: true,
      });
      await expect(modalConnectButton).toBeEnabled({ timeout: 5000 });
      await modalConnectButton.click();

      console.log(
        "[web-search-test] Clicked Connect with invalid search engine ID, waiting for error..."
      );

      await expect(page.getByText(/failed|invalid|error/i).first()).toBeVisible(
        { timeout: 20000 }
      );

      console.log(
        "[web-search-test] Error message displayed as expected for mismatched search engine ID"
      );
    });
  });

  test.describe("Brave Provider", () => {
    const BRAVE_SEARCH_API_KEY = process.env.BRAVE_SEARCH_API_KEY;

    test.skip(
      !BRAVE_SEARCH_API_KEY,
      "BRAVE_SEARCH_API_KEY environment variable not set"
    );

    test("should configure Brave as web search provider", async ({ page }) => {
      await openProviderModal(page, "Brave");

      const modalDialog = page.getByRole("dialog", { name: /set up brave/i });
      await expect(modalDialog).toBeVisible({ timeout: 10000 });

      const apiKeyInput = modalDialog.getByLabel(/api key/i);
      await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
      await apiKeyInput.clear();
      await apiKeyInput.fill(BRAVE_SEARCH_API_KEY!);

      const modalConnectButton = modalDialog.getByRole("button", {
        name: "Connect",
        exact: true,
      });
      await expect(modalConnectButton).toBeEnabled({ timeout: 5000 });
      await modalConnectButton.click();

      await expect(modalDialog).not.toBeVisible({ timeout: 30000 });
      await page.waitForLoadState("networkidle");

      const braveCard = findProviderCard(page, "Brave");
      await expect(
        braveCard.getByRole("button", { name: "Current Default" })
      ).toBeVisible({ timeout: 15000 });
    });
  });

  test.describe("Provider Switching", () => {
    const EXA_API_KEY = process.env.EXA_API_KEY;
    const GOOGLE_PSE_API_KEY = process.env.GOOGLE_PSE_API_KEY;
    const GOOGLE_PSE_SEARCH_ENGINE_ID = process.env.GOOGLE_PSE_SEARCH_ENGINE_ID;

    test.skip(
      !EXA_API_KEY || !GOOGLE_PSE_API_KEY || !GOOGLE_PSE_SEARCH_ENGINE_ID,
      "Both EXA and Google PSE credentials required"
    );

    test("should switch between configured providers", async ({ page }) => {
      const exaCard = findProviderCard(page, "Exa");
      await exaCard.waitFor({ state: "visible", timeout: 10000 });

      let connectButton = exaCard.getByRole("button", { name: "Connect" });

      if (await connectButton.isVisible()) {
        await connectButton.click();
        const exaDialog = page.getByRole("dialog", { name: /set up exa/i });
        await expect(exaDialog).toBeVisible({ timeout: 10000 });

        const apiKeyInput = exaDialog.getByLabel(/api key/i);
        await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
        await apiKeyInput.fill(EXA_API_KEY!);

        await exaDialog
          .getByRole("button", { name: "Connect", exact: true })
          .click();
        await expect(exaDialog).not.toBeVisible({ timeout: 30000 });
        await page.waitForLoadState("networkidle");
      }

      const googleCard = findProviderCard(page, "Google PSE");
      await googleCard.waitFor({ state: "visible", timeout: 10000 });

      connectButton = googleCard.getByRole("button", { name: "Connect" });

      if (await connectButton.isVisible()) {
        await connectButton.click();
        const googleDialog = page.getByRole("dialog", {
          name: /set up google pse/i,
        });
        await expect(googleDialog).toBeVisible({ timeout: 10000 });

        const searchEngineIdInput = page.locator(
          'input[placeholder="Enter search engine ID"]'
        );
        await searchEngineIdInput.waitFor({ state: "visible", timeout: 5000 });
        await searchEngineIdInput.fill(GOOGLE_PSE_SEARCH_ENGINE_ID!);

        const apiKeyInput = googleDialog.getByLabel(/api key/i);
        await apiKeyInput.waitFor({ state: "visible", timeout: 5000 });
        await apiKeyInput.fill(GOOGLE_PSE_API_KEY!);

        await googleDialog
          .getByRole("button", { name: "Connect", exact: true })
          .click();
        await expect(googleDialog).not.toBeVisible({ timeout: 30000 });
        await page.waitForLoadState("networkidle");
      }

      const exaSetDefault = exaCard.getByRole("button", {
        name: "Set as Default",
      });
      const googleSetDefault = googleCard.getByRole("button", {
        name: "Set as Default",
      });

      if (await exaSetDefault.isVisible()) {
        console.log("[web-search-test] Switching to Exa as default...");
        await exaSetDefault.click();
        await page.waitForLoadState("networkidle");
        await expect(
          exaCard.getByRole("button", { name: "Current Default" })
        ).toBeVisible({ timeout: 15000 });
        console.log("[web-search-test] Successfully switched to Exa");
      } else if (await googleSetDefault.isVisible()) {
        console.log("[web-search-test] Switching to Google PSE as default...");
        await googleSetDefault.click();
        await page.waitForLoadState("networkidle");
        await expect(
          googleCard.getByRole("button", { name: "Current Default" })
        ).toBeVisible({ timeout: 15000 });
        console.log("[web-search-test] Successfully switched to Google PSE");
      }
    });
  });
});
