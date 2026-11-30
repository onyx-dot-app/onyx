/**
 * Page Object Model for the onboarding name prompt that a user without a
 * name sees above the chat input on /app.
 */

import { type Page, type Locator, expect } from "@playwright/test";
import type { UserPersonalization } from "@/lib/types";
import { AppSidebarPage } from "@tests/e2e/pages/AppSidebarPage";

export class OnboardingNamePromptPage {
  readonly page: Page;
  readonly namePrompt: Locator;
  readonly confirmation: Locator;
  readonly chatInput: Locator;
  readonly onboardingHeader: Locator;
  readonly nameStep: Locator;
  readonly noAgentModal: Locator;
  readonly composerLoader: Locator;

  constructor(page: Page) {
    this.page = page;
    this.namePrompt = page.locator('[aria-label="non-admin-name-prompt"]');
    this.confirmation = page.locator('[aria-label="non-admin-confirmation"]');
    this.chatInput = page.locator("#onyx-chat-input");
    this.onboardingHeader = page.locator('[data-label="onboarding-header"]');
    this.nameStep = page.locator('[aria-label="onboarding-name-step"]');
    this.noAgentModal = page.getByText("No Agent Available");
    this.composerLoader = page
      .getByTestId("app-composer-row")
      .getByRole("status");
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
    await expect(this.chatInput).toBeVisible({ timeout: 15000 });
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
    await expect(this.composerLoader).toBeVisible({ timeout: 15000 });
    await expect(this.chatInput).toBeHidden();
    const loaderTop =
      (await this.composerLoader.boundingBox())?.y ?? Number.NaN;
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
    await expect(this.chatInput).toBeVisible({ timeout: 30000 });
  }

  /** Go to the next onboarding step. */
  async advanceOnboarding(): Promise<void> {
    await this.onboardingHeader.getByRole("button", { name: "Next" }).click();
  }

  /** The chat input's top edge, or NaN while it has no box. */
  async chatInputTop(): Promise<number> {
    return (await this.chatInput.boundingBox())?.y ?? Number.NaN;
  }

  /** The chat input's top edge once two readings in a row match. */
  async settledChatInputTop(): Promise<number> {
    let top = Number.NaN;
    await expect
      .poll(async () => {
        const next = await this.chatInputTop();
        const settled = next === top;
        top = next;
        return settled;
      })
      .toBe(true);
    return top;
  }

  /** Reload /app and wait for the chat input. */
  async reload(): Promise<void> {
    await this.page.reload();
    await expect(this.chatInput).toBeVisible({ timeout: 15000 });
  }
}
