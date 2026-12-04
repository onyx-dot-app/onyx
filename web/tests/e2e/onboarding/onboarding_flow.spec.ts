import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { loginAs, loginAsRandomUser, apiLogin } from "@tests/e2e/utils/auth";
import { OnboardingNamePromptPage } from "@tests/e2e/pages/OnboardingNamePromptPage";
import { AppSidebarPage } from "@tests/e2e/pages/AppSidebarPage";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { expectElementScreenshot } from "@tests/e2e/utils/visualRegression";

/**
 * Onboarding Flow E2E Tests
 *
 * Tests the 4 main user scenarios:
 * 1. Admin WITHOUT LLM providers -> Full onboarding, chat disabled
 * 2. Admin WITH LLM providers -> No full onboarding, chat enabled
 * 3. Non-admin WITHOUT LLM providers -> NonAdminStep name prompt, chat disabled
 * 4. Non-admin WITH LLM providers -> NonAdminStep name prompt, chat enabled
 *
 * Marked @exclusive because scenarios 1 & 3 delete all LLM providers.
 */

async function deleteAllProviders(client: OnyxApiClient): Promise<void> {
  const providers = await client.listLlmProviders();
  for (const provider of providers) {
    try {
      await client.deleteProvider(provider.id, { force: true });
    } catch (error) {
      console.warn(
        `Failed to delete provider ${provider.id}: ${String(error)}`
      );
    }
  }
}

async function createFreshAdmin(
  page: Page
): Promise<{ email: string; password: string }> {
  // First, log in as the existing admin so we can promote the new user
  await page.context().clearCookies();
  const { email, password } = await loginAsRandomUser(page, {
    setDisplayName: false,
  });

  // Now promote the new user to admin via the existing admin
  await page.context().clearCookies();
  await loginAs(page, "admin");
  const adminClient = new OnyxApiClient(page.request);
  await adminClient.addUserToAdminGroup(email);

  // Log back in as the new admin
  await page.context().clearCookies();
  await apiLogin(page, email, password);

  return { email, password };
}

async function createFreshUser(
  page: Page
): Promise<{ email: string; password: string }> {
  await page.context().clearCookies();
  return await loginAsRandomUser(page, { setDisplayName: false });
}

test.describe("Onboarding Flow @exclusive", () => {
  test.describe("Scenario 1: Admin WITHOUT LLM providers", () => {
    test.beforeEach(async ({ page }) => {
      // Delete all providers first (as existing admin)
      await page.context().clearCookies();
      await loginAs(page, "admin");
      const adminClient = new OnyxApiClient(page.request);
      await deleteAllProviders(adminClient);

      // Create a fresh admin user (no chat history)
      await createFreshAdmin(page);
    });

    test.afterEach(async ({ page }) => {
      // Restore providers
      await page.context().clearCookies();
      await loginAs(page, "admin");
      const adminClient = new OnyxApiClient(page.request);
      await adminClient.ensurePublicProvider();
    });

    test("shows full onboarding flow with Welcome step", async ({ page }) => {
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      const onboardingFlow = page.locator('[aria-label="onboarding-flow"]');
      await expect(onboardingFlow).toBeVisible({ timeout: 15000 });

      const header = page.locator('[data-label="onboarding-header"]');
      await expect(header).toBeVisible();
      await expect(header.getByRole("button", { name: "Next" })).toBeVisible();

      await expectElementScreenshot(header, {
        name: "onboarding-welcome-step",
      });
    });

    test("chat input bar is disabled during onboarding", async ({ page }) => {
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      await expect(page.locator('[aria-label="onboarding-flow"]')).toBeVisible({
        timeout: 15000,
      });

      const chatInput = page.locator("#onyx-chat-input");
      await expect(chatInput).toBeVisible();
      // The Disabled region that contains the input, however deep it sits.
      const disabledWrapper = page
        .locator("[data-opal-disabled]")
        .filter({ has: chatInput });
      await expect(disabledWrapper).toHaveAttribute(
        "data-opal-disabled",
        "true"
      );

      await expectElementScreenshot(chatInput, {
        name: "onboarding-chat-disabled",
      });
    });

    test("can progress through onboarding steps", async ({ page }) => {
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      const header = page.locator('[data-label="onboarding-header"]');
      await expect(header).toBeVisible({ timeout: 15000 });
      await header.getByRole("button", { name: "Next" }).click();

      const nameStep = page.locator('[aria-label="onboarding-name-step"]');
      await expect(nameStep).toBeVisible({ timeout: 10000 });
      await nameStep.getByPlaceholder("Your name").fill("Test Admin");

      await expectElementScreenshot(nameStep, {
        name: "onboarding-name-step",
      });

      const nextButton = header.getByRole("button", { name: "Next" });
      await expect(nextButton).toBeEnabled({ timeout: 10000 });
      await nextButton.click();

      const llmStep = page.locator('[aria-label="onboarding-llm-step"]');
      await expect(llmStep).toBeVisible({ timeout: 10000 });

      await expectElementScreenshot(llmStep, {
        name: "onboarding-llm-step",
      });
    });

    test("the input lands in one place after a slow load and after leaving a chat", async ({
      page,
    }) => {
      const client = new OnyxApiClient(page.request);
      const namePromptPage = new OnboardingNamePromptPage(page);

      const sessionId = await client.createChatSession("Onboarding return");
      try {
        // The user arrives after the first render
        const loaderTop = await namePromptPage.gotoBeforeUserLoads();
        await expect(namePromptPage.namePrompt).toBeVisible();
        const freshTop = await namePromptPage.composer.settledInputTop();
        // The input replaces its placeholder in place
        expect(Math.abs(freshTop - loaderTop)).toBeLessThanOrEqual(2);

        await namePromptPage.gotoChat(sessionId);
        // From the chat's layout, where the bottom row is empty
        await new AppSidebarPage(page).newSession();
        await expect(namePromptPage.namePrompt).toBeVisible();
        await expect
          .poll(async () =>
            Math.abs((await namePromptPage.composer.inputTop()) - freshTop)
          )
          .toBeLessThanOrEqual(2);
        // Stops there instead of sliding through
        expect(
          Math.abs((await namePromptPage.composer.settledInputTop()) - freshTop)
        ).toBeLessThanOrEqual(2);
      } finally {
        await client.deleteChatSession(sessionId);
      }
    });

    test("a new step keeps the input in place after the agents load late", async ({
      page,
    }) => {
      const namePromptPage = new OnboardingNamePromptPage(page);
      // The page mounts only after a retry of the agents request
      await namePromptPage.gotoAfterAgentsFail();
      await expect(namePromptPage.onboardingHeader).toBeVisible();
      const welcomeTop = await namePromptPage.composer.settledInputTop();

      await namePromptPage.advanceOnboarding();
      await expect(namePromptPage.nameStep).toBeVisible();
      expect(
        Math.abs((await namePromptPage.composer.settledInputTop()) - welcomeTop)
      ).toBeLessThanOrEqual(2);
    });
  });

  test.describe("Scenario 2: Admin WITH LLM providers", () => {
    test.beforeEach(async ({ page }) => {
      // Ensure provider exists
      await page.context().clearCookies();
      await loginAs(page, "admin");
      const adminClient = new OnyxApiClient(page.request);
      await adminClient.ensurePublicProvider();

      // Create a fresh admin user
      await createFreshAdmin(page);
    });

    test("does not show full onboarding flow", async ({ page }) => {
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      await expect(
        page.locator('[aria-label="onboarding-flow"]')
      ).not.toBeVisible({ timeout: 5000 });
    });

    test("shows name prompt (NonAdminStep) when name not set", async ({
      page,
    }) => {
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      const namePrompt = page.locator('[aria-label="non-admin-name-prompt"]');
      await expect(namePrompt).toBeVisible({ timeout: 15000 });
      await expect(
        namePrompt.getByRole("button", { name: "Save" })
      ).toBeVisible();

      await expectElementScreenshot(namePrompt, {
        name: "onboarding-admin-name-prompt",
      });
    });

    test("chat input bar is enabled", async ({ page }) => {
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      await expect(page.locator("#onyx-chat-input")).toBeVisible({
        timeout: 15000,
      });

      const chatInput = page.locator("#onyx-chat-input");
      // No disabled region contains the input.
      await expect(
        page.locator('[aria-disabled="true"]').filter({ has: chatInput })
      ).toHaveCount(0);
    });
  });

  test.describe("Scenario 3: Non-admin WITHOUT LLM providers", () => {
    test.beforeEach(async ({ page }) => {
      // Delete all providers (as existing admin)
      await page.context().clearCookies();
      await loginAs(page, "admin");
      const adminClient = new OnyxApiClient(page.request);
      await deleteAllProviders(adminClient);

      // Create a fresh non-admin user
      await createFreshUser(page);
    });

    test.afterEach(async ({ page }) => {
      // Restore providers
      await page.context().clearCookies();
      await loginAs(page, "admin");
      const adminClient = new OnyxApiClient(page.request);
      await adminClient.ensurePublicProvider();
    });

    test("shows NonAdminStep name prompt", async ({ page }) => {
      // loginAsRandomUser already navigates to /app
      const namePrompt = page.locator('[aria-label="non-admin-name-prompt"]');
      await expect(namePrompt).toBeVisible({ timeout: 15000 });
      await expect(
        namePrompt.getByRole("button", { name: "Save" })
      ).toBeVisible();

      await expectElementScreenshot(namePrompt, {
        name: "onboarding-nonadmin-name-prompt",
      });
    });

    test("does NOT show full onboarding flow", async ({ page }) => {
      await expect(
        page.locator('[aria-label="onboarding-flow"]')
      ).not.toBeVisible({ timeout: 5000 });
      await expect(
        page.locator('[aria-label="onboarding-llm-step"]')
      ).not.toBeVisible();
    });

    test("chat input bar is disabled", async ({ page }) => {
      await expect(page.locator("#onyx-chat-input")).toBeVisible({
        timeout: 15000,
      });

      const chatInput = page.locator("#onyx-chat-input");
      // The Disabled region that contains the input, however deep it sits.
      const disabledWrapper = page
        .locator("[data-opal-disabled]")
        .filter({ has: chatInput });
      await expect(disabledWrapper).toHaveAttribute(
        "data-opal-disabled",
        "true"
      );
    });

    test("can save name and see confirmation", async ({ page }) => {
      const namePrompt = page.locator('[aria-label="non-admin-name-prompt"]');
      await expect(namePrompt).toBeVisible({ timeout: 15000 });

      await namePrompt.getByPlaceholder("Your name").fill("Test User");
      await namePrompt.getByRole("button", { name: "Save" }).click();

      const confirmation = page.locator(
        '[aria-label="non-admin-confirmation"]'
      );
      await expect(confirmation).toBeVisible({ timeout: 10000 });

      await expectElementScreenshot(confirmation, {
        name: "onboarding-nonadmin-confirmation",
      });
    });
  });

  test.describe("Scenario 4: Non-admin WITH LLM providers", () => {
    test.beforeEach(async ({ page }) => {
      // Ensure provider exists
      await page.context().clearCookies();
      await loginAs(page, "admin");
      const adminClient = new OnyxApiClient(page.request);
      await adminClient.ensurePublicProvider();

      // Create a fresh non-admin user
      await createFreshUser(page);
    });

    test("shows name prompt when name not set", async ({ page }) => {
      // loginAsRandomUser already navigates to /app
      const namePrompt = page.locator('[aria-label="non-admin-name-prompt"]');
      await expect(namePrompt).toBeVisible({ timeout: 15000 });
    });

    test("chat input bar is enabled", async ({ page }) => {
      await expect(page.locator("#onyx-chat-input")).toBeVisible({
        timeout: 15000,
      });

      const chatInput = page.locator("#onyx-chat-input");
      // No disabled region contains the input.
      await expect(
        page.locator('[aria-disabled="true"]').filter({ has: chatInput })
      ).toHaveCount(0);
    });

    test("after setting name, shows confirmation then no onboarding UI", async ({
      page,
    }) => {
      const onboarding = new OnboardingNamePromptPage(page);
      const { namePrompt, confirmation } = onboarding;
      await expect(namePrompt).toBeVisible({ timeout: 15000 });

      await namePrompt.getByPlaceholder("Your name").fill("E2E User");
      await namePrompt.getByRole("button", { name: "Save" }).click();

      await expect(confirmation).toBeVisible({ timeout: 10000 });

      await expectElementScreenshot(confirmation, {
        name: "onboarding-nonadmin-with-llm-confirmation",
      });

      await confirmation.getByRole("button").first().click();
      await expect(namePrompt).not.toBeVisible({ timeout: 5000 });
      await expect(confirmation).not.toBeVisible();

      // The name is saved as the preferred name, so a page load keeps it.
      // A user without a full name gets it as the full name too, which admin
      // views and search show.
      const personalization = await onboarding.fetchPersonalization();
      expect(personalization.preferred_name).toBe("E2E User");
      expect(personalization.name).toBe("E2E User");
      await onboarding.reload();
      await expect(namePrompt).not.toBeVisible();
    });
  });
});
