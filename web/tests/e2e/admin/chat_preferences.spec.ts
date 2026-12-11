import { test } from "@tests/e2e/fixtures/base";
import { ChatPreferencesPage } from "@tests/e2e/pages/ChatPreferencesPage";

test("an opening section keeps its content in place when a setting scrolls into view", async ({
  page,
}) => {
  const preferences = new ChatPreferencesPage(page);
  await preferences.goto();

  await preferences.openAdvancedOptionsFrozen();
  await preferences.scrollToDisableDefaultChatSwitch();

  await preferences.expectAdvancedOptionsUnscrolled();
});
