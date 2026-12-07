/**
 * Page Object Model for the onboarding flow above the chat input on /app.
 * Admins and members both walk it; the member flow has no workspace steps.
 */

import { type Page, type Locator, expect } from "@playwright/test";
import type { UserPersonalization } from "@/lib/types";
import { AppComposerPage } from "@tests/e2e/pages/AppComposerPage";
import { AppSidebarPage } from "@tests/e2e/pages/AppSidebarPage";

export class OnboardingNamePromptPage {
  readonly page: Page;
  readonly onboardingFlow: Locator;
  readonly composer: AppComposerPage;
  readonly onboardingHeader: Locator;
  readonly nameStep: Locator;
  readonly noAgentModal: Locator;

  constructor(page: Page) {
    this.page = page;
    this.onboardingFlow = page.locator('[aria-label="onboarding-flow"]');
    this.composer = new AppComposerPage(page);
    this.onboardingHeader = page.locator('[data-label="onboarding-header"]');
    this.nameStep = page.locator('[aria-label="onboarding-name-step"]');
    this.noAgentModal = page.getByText("No Agent Available");
  }

  /** The signed-in user's saved personalization, read from `/api/me`. */
  async fetchPersonalization(): Promise<UserPersonalization> {
    const response = await this.page.request.get("/api/me");
    expect(response.ok()).toBe(true);
    const me = (await response.json()) as {
      personalization: UserPersonalization;
    };
    return me.personalization;
  }

  /** Open a chat session and wait for the chat input. */
  async gotoChat(chatSessionId: string): Promise<void> {
    await this.page.goto(`/app?chatId=${chatSessionId}`);
    await expect(this.composer.input).toBeVisible({ timeout: 15000 });
  }

  /** Open /app and hold the user's `/api/me` response. The welcome screen
   *  must not show the chat input before it knows the user, so it cannot
   *  render in one layout and then move into the onboarding layout. Returns
   *  the top edge of the placeholder that holds the input's place. */
  async gotoBeforeUserLoads(): Promise<number> {
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let markRequested = () => {};
    const requested = new Promise<void>((resolve) => {
      markRequested = resolve;
    });
    await this.page.route("**/api/me", async (route) => {
      markRequested();
      await held;
      await route.continue();
    });
    await this.page.goto("/app");
    await requested;
    await expect(this.composer.loader).toBeVisible({ timeout: 15000 });
    await expect(this.composer.input).toBeHidden();
    const loaderTop = (await this.composer.loaderBox()).top;
    release();
    return loaderTop;
  }

  /** Open /app with the agents request failing and the user's `/api/me`
   *  response held until the no-agent modal shows. The user then loads under
   *  the modal, and a later retry of the agents request mounts the page. */
  async gotoAfterAgentsFail(): Promise<void> {
    let failing = true;
    let releaseUser = () => {};
    const userHeld = new Promise<void>((resolve) => {
      releaseUser = resolve;
    });
    await this.page.route("**/api/persona", (route) =>
      failing ? route.fulfill({ status: 500, body: "{}" }) : route.continue()
    );
    await this.page.route("**/api/me", async (route) => {
      await userHeld;
      await route.continue();
    });
    await this.page.goto("/app");
    await expect(this.noAgentModal).toBeVisible({ timeout: 15000 });
    releaseUser();
    await expect(new AppSidebarPage(this.page).accountMenu).toBeAttached();
    failing = false;
    await expect(this.composer.input).toBeVisible({ timeout: 30000 });
  }

  /** Go to the next onboarding step. */
  async advanceOnboarding(): Promise<void> {
    await this.onboardingHeader.getByRole("button", { name: "Next" }).click();
  }

  /** From the intro, fill in the Full Name and go on to the step after it. */
  async enterFullName(name: string): Promise<void> {
    await this.advanceOnboarding();
    await expect(this.nameStep).toBeVisible({ timeout: 10000 });
    await this.nameStep.getByPlaceholder("Your name").fill(name);
    const next = this.onboardingHeader.getByRole("button", { name: "Next" });
    await expect(next).toBeEnabled();
    // Leaving the field saves the name.
    await next.click();
  }

  /** On the last step, close the flow. */
  async finishOnboarding(): Promise<void> {
    await this.onboardingHeader
      .getByRole("button", { name: "Finish Setup" })
      .click();
    await expect(this.onboardingFlow).toBeHidden({ timeout: 10000 });
  }

  /** Reload /app and wait for the chat input. */
  async reload(): Promise<void> {
    await this.page.reload();
    await expect(this.composer.input).toBeVisible({ timeout: 15000 });
  }
}
