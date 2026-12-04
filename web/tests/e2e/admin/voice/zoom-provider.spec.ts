import { expect, test } from "@playwright/test";
import { AdminVoiceProvidersPage } from "@tests/e2e/pages/AdminVoiceProvidersPage";
import { loginAs } from "@tests/e2e/utils/auth";
import {
  captureProviderSaves,
  mockAdminProviders,
  savedModels,
  type MockProvider,
} from "@tests/e2e/admin/voice/voiceMocks";

const ZOOM_PROVIDER: MockProvider = {
  id: 7,
  name: "Zoom AI Services",
  provider: "zoom_ai",
  api_key: "zm-***masked-key***",
  api_secret: "********",
  api_base: null,
  voice_config: { language: "xx-XX", passthrough: "keep-me" },
  model_configurations: [
    {
      id: 71,
      name: "zoom-decisions",
      display_name: "Zoom Decisions",
      is_visible: false,
      supports_decisions: true,
    },
    {
      id: 72,
      name: "scribe-live",
      display_name: "Zoom Scribe Live",
      is_visible: true,
      supports_stt: true,
    },
  ],
};

test.describe("Zoom provider", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
  });

  test("connects Zoom from Voice with its key, secret, models and language", async ({
    page,
  }) => {
    await mockAdminProviders(page, []);
    const { tests, saves } = await captureProviderSaves(page);

    const voicePage = new AdminVoiceProvidersPage(page);
    await voicePage.goto();
    await voicePage.openAddModal("Zoom", "Zoom Scribe");
    await voicePage.expectZoomFields();
    await voicePage.expectLanguageValue("en-US");

    await voicePage.fillCredentials({
      apiKey: "zoom-raw-key",
      apiSecret: "zoom-raw-secret",
    });
    await voicePage.selectLanguage("fr-FR");
    await voicePage.connect();

    await expect.poll(() => tests.length).toBe(1);
    await expect.poll(() => saves.length).toBe(1);

    expect(tests[0]).toMatchObject({
      provider: "zoom_ai",
      api_key: "zoom-raw-key",
      api_secret: "zoom-raw-secret",
      api_secret_changed: true,
      voice_config: { language: "fr-FR" },
    });
    expect(saves[0]).toMatchObject({
      provider: "zoom_ai",
      api_key: "zoom-raw-key",
      api_secret: "zoom-raw-secret",
      api_key_changed: true,
      api_secret_changed: true,
      voice_config: { language: "fr-FR" },
    });
    // One provider holds the decision models and the Scribe model.
    expect(savedModels(saves[0])).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ name: "scribe-live", is_visible: true }),
        expect.objectContaining({
          name: "zoom-decisions",
          is_visible: false,
          supports_decisions: true,
        }),
      ])
    );
  });

  test("edits Zoom without resending its stored key and secret", async ({
    page,
  }) => {
    await mockAdminProviders(page, [ZOOM_PROVIDER], {
      default_stt: { provider_id: 7, model_name: "scribe-live" },
    });
    const { tests, saves } = await captureProviderSaves(page);

    const voicePage = new AdminVoiceProvidersPage(page);
    await voicePage.goto();
    await voicePage.openEditModal("Zoom AI Services");
    await voicePage.expectZoomFields();
    // A stored language Zoom does not offer falls back to the first one.
    await voicePage.expectLanguageValue("en-US");

    await voicePage.selectLanguage("pt-BR");
    await voicePage.update();

    await expect.poll(() => saves.length).toBe(1);
    // The credentials did not change, so nothing is tested.
    expect(tests).toHaveLength(0);
    expect(saves[0]).toMatchObject({
      id: 7,
      provider: "zoom_ai",
      api_key_changed: false,
      api_secret_changed: false,
      voice_config: { language: "pt-BR", passthrough: "keep-me" },
    });
    expect(saves[0]?.api_key).toBeUndefined();
    expect(saves[0]?.api_secret).toBeUndefined();
  });
});
