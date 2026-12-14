import { test, expect } from "@tests/e2e/fixtures/base";
import type { Page } from "@playwright/test";
import { loginAsRandomUser } from "../utils/auth";
import { expectElementScreenshot } from "../utils/visualRegression";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import type { ShareChatDialog } from "@tests/e2e/pages/ShareChatDialog";

test.describe("Share Chat Session Modal", () => {
  test.describe.configure({ mode: "serial" });

  let page: Page;
  let chatPage: ChatPage;
  let share: ShareChatDialog;

  test.beforeAll(async ({ browser }) => {
    page = await browser.newPage();
    await loginAsRandomUser(page);
    chatPage = new ChatPage(page);
    share = chatPage.shareDialog;
    await chatPage.inputBar.fill("Hello for share test");
    await chatPage.inputBar.send();
    await expect(page).toHaveURL(/chatId=/, { timeout: 15000 });
    await expect(chatPage.shareMenuButton).toBeVisible();
  });

  test.afterAll(async () => {
    await page.close();
  });

  test("shows Private selected by default", async () => {
    await chatPage.openShareModal();

    await expect(share.dialog).toBeVisible();

    await expect(share.privateOption).toHaveAttribute(
      "data-interactive-state",
      "filled"
    );

    await expect(share.submit).toHaveText("Create Share Link");
    await expect(share.submit).toBeDisabled();

    await expect(share.cancel).toBeVisible();

    await expectElementScreenshot(share.dialog, {
      name: "share-modal-default-private",
    });

    await share.dismiss();
  });

  test("selecting Your Organization changes submit text", async () => {
    await chatPage.openShareModal();

    await share.publicOption.click();

    await expect(share.submit).toHaveText("Create Share Link");

    await expect(share.cancel).toBeVisible();

    await expectElementScreenshot(share.dialog, {
      name: "share-modal-public-selected",
    });

    await share.dismiss();
  });

  test("Cancel closes modal without API calls", async () => {
    let patchCallCount = 0;
    await page.route("**/api/chat/chat-session/*", async (route) => {
      if (route.request().method() === "PATCH") {
        patchCallCount++;
      }
      await route.continue();
    });

    await chatPage.openShareModal();

    await share.cancel.click();

    await expect(share.dialog).toBeHidden({ timeout: 5000 });
    expect(patchCallCount).toBe(0);

    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("X button closes modal without API calls", async () => {
    let patchCallCount = 0;
    await page.route("**/api/chat/chat-session/*", async (route) => {
      if (route.request().method() === "PATCH") {
        patchCallCount++;
      }
      await route.continue();
    });

    await chatPage.openShareModal();

    await share.close.click();

    await expect(share.dialog).toBeHidden({ timeout: 5000 });
    expect(patchCallCount).toBe(0);

    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("shows the created link when the browser denies clipboard access", async () => {
    await page.context().grantPermissions([]);
    await chatPage.openShareModal();

    await share.publicOption.click();
    expect(await share.submitPrivacyChange()).toEqual({
      sharing_status: "public",
    });

    await share.expectToast(
      "Chat shared. Select the link and copy it manually."
    );
    await expect(share.link).toHaveValue(/\/app\/shared\//, { timeout: 5000 });

    await expect(share.submit).toHaveText("Copy Link");
    await expect(share.dialog).toHaveAccessibleName(/^Chat shared/);
    await expect(share.cancel).toBeHidden();

    // The button stays disabled (isLoading) until refreshChatSessions
    // completes; wait for the settled state so the screenshot doesn't race it
    await expect(share.submit).toBeEnabled();

    await expectElementScreenshot(share.dialog, {
      name: "share-modal-link-created",
      mask: ['[aria-label="share-modal-link-input"]'],
    });

    await share.dismiss();
  });

  test("Copy Link triggers clipboard copy", async () => {
    await page
      .context()
      .grantPermissions(["clipboard-read", "clipboard-write"]);
    await chatPage.openShareModal();

    await expect(share.link).toBeVisible({ timeout: 5000 });

    await expect(share.submit).toHaveText("Copy Link");

    await share.submit.click();

    await share.expectToast("Share link copied to clipboard!");

    await chatPage.expectClipboardText(await share.link.inputValue());

    await share.dismiss();
  });

  test("making chat private again calls API and closes modal", async () => {
    await chatPage.openShareModal();

    await share.privateOption.click();

    await expect(share.submit).toHaveText("Make Private");

    expect(await share.submitPrivacyChange()).toEqual({
      sharing_status: "private",
    });

    await expect(share.dialog).toBeHidden({ timeout: 5000 });

    await share.expectToast("Chat is now private");
  });
});
