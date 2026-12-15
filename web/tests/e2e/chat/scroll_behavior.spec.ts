import { test, expect } from "@tests/e2e/fixtures/base";
import type { Page } from "@playwright/test";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import { sendMessage, startNewChat } from "@tests/e2e/utils/chatActions";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { SettingsAppearancePage } from "@tests/e2e/pages/SettingsAppearancePage";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";

/** A message offset below the container's top edge, within ~150px of it. */
function nearTop(offset: number): boolean {
  return offset >= 0 && offset < 150;
}

/** Sets auto-scroll on the Appearance tab, then returns to chat in the app. */
async function setAutoScroll(page: Page, enabled: boolean) {
  const appearancePage = new SettingsAppearancePage(page);
  await appearancePage.openFromUserMenu();
  await appearancePage.setAutoScroll(enabled);

  await new AppShellPage(page).clickRailTab("chat");
}

/**
 * Helper to get the scroll container element
 */
function getScrollContainer(page: Page) {
  return page.getByTestId("chat-scroll-container");
}

test.describe("Chat Scroll Behavior", () => {
  test.describe.configure({ mode: "serial" });

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    await page.goto("/app");
    await Promise.all([
      page.getByTestId("AppSidebar/new-session").waitFor(),
      page.getByText("Projects").first().waitFor(),
    ]);
  });

  // TODO(Nik): https://linear.app/onyx-app/issue/ENG-3422/playwright-tests-for-scroll-behavior
  test.skip("Opening existing conversation positions correctly", async ({
    page,
  }) => {
    await setAutoScroll(page, false);

    await sendMessage(
      page,
      "Message 1: Creating some content to enable scrolling"
    );
    await sendMessage(page, "Message 2: More content for the scroll test");

    await page.reload();
    await Promise.all([
      page.getByTestId("AppSidebar/new-session").waitFor(),
      page.getByText("Projects").first().waitFor(),
    ]);

    await page
      .locator('[data-scroll-ready="true"]')
      .waitFor({ timeout: 30000 });

    const lastUserMessage = page.locator("#onyx-human-message").last();
    await lastUserMessage.waitFor({ state: "visible", timeout: 30000 });

    const isPositionedCorrectly = await lastUserMessage.evaluate(
      (el: HTMLElement) => {
        const scrollContainer = el.closest(".overflow-y-auto");
        if (!scrollContainer) return false;

        const containerRect = scrollContainer.getBoundingClientRect();
        const elementRect = el.getBoundingClientRect();

        return elementRect.top - containerRect.top < 100;
      }
    );

    expect(isPositionedCorrectly).toBe(true);
  });

  test("Auto-scroll ON: scrolls to bottom on new message", async ({ page }) => {
    // Ensure auto-scroll is ON (default)
    await setAutoScroll(page, true);

    await sendMessage(page, "Hello, this is a test message");

    await sendMessage(page, "Another message to test scrolling behavior");

    // The scroll container should settle at the bottom. Poll because the
    // send's smooth scroll to the new turn and streaming-driven layout
    // resizes are still in flight when sendMessage resolves.
    const scrollContainer = getScrollContainer(page);
    await expect
      .poll(
        () =>
          scrollContainer.evaluate((el: HTMLElement) =>
            Math.abs(el.scrollHeight - el.scrollTop - el.clientHeight)
          ),
        { timeout: 10_000 }
      )
      .toBeLessThan(10);
  });
});

/**
 * Tests for turn anchoring.
 *
 * The latest turn's min-height creates a "fresh chat" effect where new messages
 * appear at the top of the viewport (below the header), giving each exchange
 * a clean slate appearance while preserving scroll-up access to history.
 */
test.describe("Turn anchoring - Fresh Chat Effect", () => {
  test.describe.configure({ mode: "serial" });

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    await page.goto("/app");
    await Promise.all([
      page.getByTestId("AppSidebar/new-session").waitFor(),
      page.getByText("Projects").first().waitFor(),
    ]);
  });

  test("Follow-up message appears near top of viewport (fresh chat effect)", async ({
    page,
  }) => {
    // First, create some conversation history
    await sendMessage(
      page,
      "This is the first message to establish conversation history"
    );

    await sendMessage(
      page,
      "This follow-up message should appear near the top of the viewport"
    );

    const chat = new ChatPage(page);
    await expect
      .poll(async () => nearTop(await chat.latestHumanMessageOffset()), {
        timeout: 5000,
      })
      .toBe(true);
  });

  test("A reloaded chat keeps the space below its latest turn", async ({
    page,
  }) => {
    // The space is layout (the latest turn's min-height), not a side effect
    // of sending, so a chat opened without a send has it too.
    const chat = new ChatPage(page);
    await sendMessage(page, "Test message to initialize chat");
    await sendMessage(page, "Follow-up message");
    await expect
      .poll(async () => nearTop(await chat.latestHumanMessageOffset()), {
        timeout: 5000,
      })
      .toBe(true);
    const sentOffset = await chat.latestHumanMessageOffset();

    // The mock reply is short, so without the space the message would sit
    // far lower after the reload than where the send put it.
    await chat.reload();
    await chat.waitForScrollReady();
    await expect
      .poll(
        async () =>
          Math.abs((await chat.latestHumanMessageOffset()) - sentOffset),
        { timeout: 5000 }
      )
      .toBeLessThanOrEqual(2);
  });

  test("User can scroll up to see previous messages after fresh chat effect", async ({
    page,
  }) => {
    await sendMessage(page, "First message in the conversation");
    await sendMessage(page, "Second message in the conversation");

    await sendMessage(page, "Third message - should be at top");

    const scrollContainer = getScrollContainer(page);
    await scrollContainer.evaluate((el: HTMLElement) => {
      // The chat treats an upward scroll as the user's only after input.
      el.dispatchEvent(new WheelEvent("wheel"));
      el.scrollTo({ top: 0, behavior: "instant" });
    });

    await expect
      .poll(() => scrollContainer.evaluate((el: HTMLElement) => el.scrollTop), {
        timeout: 5000,
      })
      .toBeLessThanOrEqual(1);

    // Verify the first message is now visible
    const firstUserMessage = page.locator("#onyx-human-message").first();
    await expect(firstUserMessage).toBeVisible();

    // Verify the first message content
    await expect(firstUserMessage).toContainText("First message");
  });

  test("Scroll container remains at bottom after AI response completes", async ({
    page,
  }) => {
    await sendMessage(page, "Please respond with a short message");

    // After AI response completes, verify we settle at the bottom (poll: the
    // smooth scroll / spacer resize may still be in flight when sendMessage
    // resolves). Allow a small tolerance (10px) for rounding.
    const scrollContainer = getScrollContainer(page);
    await expect
      .poll(
        () =>
          scrollContainer.evaluate((el: HTMLElement) =>
            Math.abs(el.scrollHeight - el.scrollTop - el.clientHeight)
          ),
        { timeout: 10_000 }
      )
      .toBeLessThan(10);
  });

  test("The conversation scrolls under the composer and ends above it", async ({
    page,
  }) => {
    await sendMessage(page, "First message in the conversation");
    await sendMessage(page, "Second message in the conversation");

    await new ChatPage(page).expectConversationUnderComposer();
  });
});
