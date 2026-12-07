import { expect, test } from "@playwright/test";
import { AdminVoiceProvidersPage } from "@tests/e2e/pages/AdminVoiceProvidersPage";
import { AdminDecisionModelsPage } from "@tests/e2e/pages/AdminDecisionModelsPage";
import { loginAs } from "@tests/e2e/utils/auth";
import {
  captureDecisionProviderSaves,
  captureProviderSaves,
  mockAdminProviders,
  savedModels,
  type MockProvider,
} from "@tests/e2e/admin/voice/voiceMocks";

// Zoom Scribe's voice provider. Zoom AI Decisions is a separate provider.
const ZOOM_PROVIDER: MockProvider = {
  id: 7,
  name: "Zoom AI Services (Voice)",
  provider: "zoom_ai",
  purpose: "voice",
  api_key: "zm-***masked-key***",
  api_secret: "********",
  api_base: null,
  voice_config: { language: "xx-XX", passthrough: "keep-me" },
  model_configurations: [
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

  test("connects Zoom Scribe from Voice as a voice provider", async ({
    page,
  }) => {
    await mockAdminProviders(page, []);
    const { tests, saves } = await captureProviderSaves(page);

    const voicePage = new AdminVoiceProvidersPage(page);
    await voicePage.goto();
    await voicePage.openAddModal("Zoom", "Zoom Scribe");
    await voicePage.expectZoomFields();
    await voicePage.expectLanguageValue("en-US");
    // The voice provider holds no decision models.
    await expect(voicePage.modelCheckbox("Zoom Decisions")).toHaveCount(0);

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
      purpose: "voice",
      api_key: "zoom-raw-key",
      api_secret: "zoom-raw-secret",
      api_key_changed: true,
      api_secret_changed: true,
      voice_config: { language: "fr-FR" },
    });
    expect(savedModels(saves[0]).map((model) => model.name)).toEqual([
      "scribe-live",
    ]);
  });

  test("edits Zoom Scribe without resending its stored key and secret", async ({
    page,
  }) => {
    await mockAdminProviders(page, [ZOOM_PROVIDER], {
      default_stt: { provider_id: 7, model_name: "scribe-live" },
    });
    const { tests, saves } = await captureProviderSaves(page);

    const voicePage = new AdminVoiceProvidersPage(page);
    await voicePage.goto();
    await voicePage.openEditModal("Zoom AI Services (Voice)");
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
      purpose: "voice",
      api_key_changed: false,
      api_secret_changed: false,
      voice_config: { language: "pt-BR", passthrough: "keep-me" },
    });
    expect(saves[0]?.api_key).toBeUndefined();
    expect(saves[0]?.api_secret).toBeUndefined();
  });

  test("connects Zoom AI Decisions from Decisions as its own provider", async ({
    page,
  }) => {
    await mockAdminProviders(page, []);
    const { tests, saves } = await captureDecisionProviderSaves(page);

    const decisionsPage = new AdminDecisionModelsPage(page);
    await decisionsPage.open();
    await decisionsPage.openZoomSetup();
    await decisionsPage.fillCredentials("zoom-raw-key", "zoom-raw-secret");
    await decisionsPage.modelCheckbox("Zoom Decisions").check();
    await decisionsPage.connect();

    await expect.poll(() => tests.length).toBe(1);
    await expect.poll(() => saves.length).toBe(1);
    expect(tests[0]).toMatchObject({
      provider: "zoom_ai",
      api_key: "zoom-raw-key",
      api_secret: "zoom-raw-secret",
      api_secret_changed: true,
      model: "zoom-decisions",
    });
    expect(saves[0]).toMatchObject({
      provider: "zoom_ai",
      api_key: "zoom-raw-key",
      api_secret: "zoom-raw-secret",
      api_key_changed: true,
      api_secret_changed: true,
      selected_model_names: ["zoom-decisions"],
    });
  });
});
