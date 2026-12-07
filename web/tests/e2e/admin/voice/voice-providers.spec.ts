import { expect, test } from "@playwright/test";
import { AdminLanguageModelsPage } from "@tests/e2e/pages/AdminLanguageModelsPage";
import { AdminVoiceProvidersPage } from "@tests/e2e/pages/AdminVoiceProvidersPage";
import { loginAs } from "@tests/e2e/utils/auth";
import {
  captureProviderSaves,
  mockAdminProviders,
  savedModels,
  type MockProvider,
  type RequestBody,
} from "@tests/e2e/admin/voice/voiceMocks";

// OpenAI's voice provider: a row apart from its chat provider.
const OPENAI_PROVIDER: MockProvider = {
  id: 5,
  name: "OpenAI (Voice)",
  provider: "openai",
  purpose: "voice",
  api_key: "sk-***masked***",
  api_base: null,
  model_configurations: [
    {
      id: 52,
      name: "whisper-1",
      display_name: "Whisper v1",
      is_visible: true,
      supports_stt: true,
    },
    {
      id: 53,
      name: "tts-1",
      display_name: "TTS-1",
      is_visible: true,
      supports_tts: true,
    },
    {
      id: 54,
      name: "tts-1-hd",
      display_name: "TTS-1 HD",
      is_visible: false,
      supports_tts: true,
    },
  ],
};

const ELEVENLABS_PROVIDER: MockProvider = {
  id: 6,
  name: "ElevenLabs",
  provider: "elevenlabs",
  api_key: "el-***masked***",
  api_base: null,
  voice_config: { default_voice: "voice-a" },
  model_configurations: [
    {
      id: 61,
      name: "eleven_multilingual_v2",
      display_name: "Multilingual v2",
      is_visible: true,
      supports_tts: true,
    },
  ],
};

test.describe("Voice providers", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
  });

  test("connects ElevenLabs from the Voice group as a provider", async ({
    page,
  }) => {
    await mockAdminProviders(page, []);
    await page.route("**/api/admin/llm/voices?*", async (route) => {
      await route.fulfill({
        status: 200,
        json: [
          { id: "voice-a", name: "Voice A" },
          { id: "voice-b", name: "Voice B" },
        ],
      });
    });
    const { tests, saves } = await captureProviderSaves(page);

    const voicePage = new AdminVoiceProvidersPage(page);
    await voicePage.goto();
    await voicePage.openAddModal("ElevenLabs", "ElevenLabs");
    await voicePage.fillCredentials({ apiKey: "el-raw-key" });
    // A new provider starts on the first voice.
    await expect(
      voicePage.modal.getByRole("combobox", { name: "Voice" })
    ).toHaveValue("Voice A");
    await voicePage.connect();

    await expect.poll(() => saves.length).toBe(1);
    expect(tests[0]).toMatchObject({
      provider: "elevenlabs",
      api_key: "el-raw-key",
    });
    expect(saves[0]).toMatchObject({
      provider: "elevenlabs",
      api_key: "el-raw-key",
      api_key_changed: true,
      purpose: "voice",
      voice_config: { default_voice: "voice-a" },
    });
    expect(savedModels(saves[0])).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ name: "scribe_v1", supports_stt: true }),
        expect.objectContaining({
          name: "eleven_multilingual_v2",
          supports_tts: true,
        }),
      ])
    );
  });

  test("selects TTS-1 and TTS-1 HD on the OpenAI voice provider", async ({
    page,
  }) => {
    await mockAdminProviders(page, [OPENAI_PROVIDER], {
      default_stt: { provider_id: 5, model_name: "whisper-1" },
      default_tts: { provider_id: 5, model_name: "tts-1" },
    });
    await page.route("**/api/admin/llm/provider/5/voices", async (route) => {
      await route.fulfill({
        status: 200,
        json: [{ id: "alloy", name: "Alloy" }],
      });
    });
    const { saves } = await captureProviderSaves(page);

    const voicePage = new AdminVoiceProvidersPage(page);
    await voicePage.goto();
    // The provider card lists the capabilities it holds defaults for.
    const card = voicePage.providerCard("OpenAI (Voice)");
    await expect(card).toContainText("Default provider for:");
    await expect(card).toContainText("Speech to Text");
    await expect(card).toContainText("Text to Speech");

    // The voice row opens the voice modal: voice models only.
    await voicePage.openEditModal("OpenAI (Voice)");
    await expect(voicePage.modelCheckbox("TTS-1")).toBeChecked();
    await expect(voicePage.modal.getByText("GPT-6 Sol")).toHaveCount(0);
    await voicePage.modelCheckbox("TTS-1 HD").check();
    await voicePage.update();

    await expect.poll(() => saves.length).toBe(1);
    expect(saves[0]).toMatchObject({ id: 5, purpose: "voice" });
    const models = savedModels(saves[0]);
    expect(models).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ name: "tts-1", is_visible: true }),
        expect.objectContaining({ name: "tts-1-hd", is_visible: true }),
        expect.objectContaining({ name: "whisper-1", is_visible: true }),
      ])
    );
    // A voice row holds no chat models.
    expect(
      models.every((model) => model.supports_stt || model.supports_tts)
    ).toBe(true);
  });

  test("sets the voice defaults on Default Models", async ({ page }) => {
    await mockAdminProviders(page, [OPENAI_PROVIDER, ELEVENLABS_PROVIDER], {
      default_stt: { provider_id: 5, model_name: "whisper-1" },
      default_tts: { provider_id: 5, model_name: "tts-1" },
    });
    const defaultChanges: RequestBody[] = [];
    await page.route("**/api/admin/llm/defaults", async (route) => {
      defaultChanges.push(route.request().postDataJSON() as RequestBody);
      await route.fulfill({ status: 200, json: null });
    });

    const defaultModels = new AdminLanguageModelsPage(page);
    await defaultModels.gotoDefaultModels();
    await expect(
      defaultModels.defaultModelSelect("Text to Speech Model")
    ).toHaveValue("TTS-1");
    await defaultModels.pickDefaultModel(
      "Text to Speech Model",
      "Multilingual v2"
    );

    await expect.poll(() => defaultChanges.length).toBe(1);
    expect(defaultChanges[0]).toEqual({
      default_changes: {
        tts: { provider_id: 6, model_name: "eleven_multilingual_v2" },
      },
    });
  });
});
