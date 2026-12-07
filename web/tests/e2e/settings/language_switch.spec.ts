import { test } from "@playwright/test";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import { SettingsAppearancePage } from "@tests/e2e/pages/SettingsAppearancePage";

const LOCALES = [
  { endonym: "Español", lang: "es", marker: "Apariencia" },
  { endonym: "日本語", lang: "ja", marker: "外観" },
] as const;

const WORKSPACE_DEFAULT_OPTION = "Global Default";

for (const { endonym, lang, marker } of LOCALES) {
  test(`language picker switches the UI locale to ${lang} and persists`, async ({
    page,
  }) => {
    await loginAsRandomUser(page);

    const settingsPage = new SettingsAppearancePage(page);
    await settingsPage.goto();

    await settingsPage.switchLanguage(WORKSPACE_DEFAULT_OPTION, endonym);
    await settingsPage.expectLocale(lang, marker);

    await settingsPage.reload();
    await settingsPage.expectLocale(lang, marker);

    await settingsPage.switchLanguage(endonym, "English");
    await settingsPage.expectLocale("en", "Appearance");
  });
}
