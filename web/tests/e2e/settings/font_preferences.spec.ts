import { expect, test } from "@playwright/test";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import { sendMessage } from "@tests/e2e/utils/chatActions";
import { mockLlmNonce } from "@tests/e2e/utils/mockLlm";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { SettingsAppearancePage } from "@tests/e2e/pages/SettingsAppearancePage";

const OPENDYSLEXIC_FAMILY = /openDyslexic/i;
const HANKEN_GROTESK_FAMILY = /Hanken.Grotesk/i;
const DM_MONO_FAMILY = /DM.Mono/i;
const DEFAULT_LETTER_SPACING = "normal";
const OPENDYSLEXIC_LETTER_SPACING = "-0.84px";
const MAX_OPENDYSLEXIC_WIDTH_RATIO = 1.25;

test("interface font applies at once and renders from the server after a reload", async ({
  page,
}) => {
  await loginAsRandomUser(page);

  const settingsPage = new SettingsAppearancePage(page);
  await settingsPage.goto();
  await settingsPage.expectInterfaceLetterSpacing(DEFAULT_LETTER_SPACING);
  const defaultWidth = await settingsPage.interfaceFontTitleWidth();
  const defaultMonospace = await settingsPage.monospaceSpacing();
  for (const { fontFamily } of defaultMonospace) {
    expect(fontFamily).toMatch(DM_MONO_FAMILY);
  }

  await settingsPage.chooseAppearanceOption(
    settingsPage.interfaceFontSelect,
    "OpenDyslexic"
  );
  await settingsPage.expectInterfaceFont("opendyslexic", OPENDYSLEXIC_FAMILY);
  await settingsPage.expectInterfaceLetterSpacing(OPENDYSLEXIC_LETTER_SPACING);
  const widthRatio =
    (await settingsPage.interfaceFontTitleWidth()) / defaultWidth;
  expect(widthRatio).toBeGreaterThan(1);
  expect(widthRatio).toBeLessThan(MAX_OPENDYSLEXIC_WIDTH_RATIO);
  expect(await settingsPage.monospaceSpacing()).toEqual(defaultMonospace);

  await settingsPage.expectServerRenderedAppearance(
    "data-interface-font",
    "opendyslexic"
  );
  await settingsPage.reload();
  await settingsPage.expectInterfaceFont("opendyslexic", OPENDYSLEXIC_FAMILY);
});

test("the response font applies to answers in a chat", async ({ page }) => {
  await loginAsRandomUser(page);

  const settingsPage = new SettingsAppearancePage(page);
  await settingsPage.goto();
  await settingsPage.chooseAppearanceOption(
    settingsPage.interfaceFontSelect,
    "OpenDyslexic"
  );
  await settingsPage.chooseAppearanceOption(
    settingsPage.responseFontSelect,
    "Default"
  );

  const chatPage = new ChatPage(page);
  await chatPage.goto();
  await sendMessage(page, `Answer in the response font. ${mockLlmNonce()}`);

  await settingsPage.expectInterfaceFont("opendyslexic", OPENDYSLEXIC_FAMILY);
  await chatPage.expectAnswerFont(HANKEN_GROTESK_FAMILY);
  await chatPage.expectAnswerLetterSpacing(DEFAULT_LETTER_SPACING);
});
