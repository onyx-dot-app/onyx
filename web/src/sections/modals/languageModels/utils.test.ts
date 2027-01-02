import {
  mergeFetchedModelConfigurations,
  withFetchedModels,
  modelConfigurationRequest,
  type ImageModelCandidate,
  type ImageModelChange,
} from "@/sections/modals/languageModels/utils";
import type { ModelConfiguration } from "@/lib/languageModels/types";

const chatModel: ModelConfiguration = {
  name: "gpt-6-luna",
  is_enabled: true,
  max_input_tokens: null,
  supports_image_input: true,
  supports_reasoning: false,
};

describe("mergeFetchedModelConfigurations", () => {
  it("keeps a saved context window that the listing does not give", () => {
    const merged = mergeFetchedModelConfigurations(
      [{ ...chatModel, max_input_tokens: null }],
      [{ ...chatModel, max_input_tokens: 64000 }]
    );

    expect(merged[0]?.max_input_tokens).toBe(64000);
  });

  it("drops a prior context window when the listing names another model", () => {
    const merged = mergeFetchedModelConfigurations(
      [{ ...chatModel, base_model: "gpt-5", max_input_tokens: null }],
      [{ ...chatModel, base_model: null, max_input_tokens: 30976 }]
    );

    expect(merged[0]?.max_input_tokens).toBeNull();
  });

  it("keeps a prior context window when the listing names the model the name already is", () => {
    const merged = mergeFetchedModelConfigurations(
      [{ ...chatModel, base_model: "gpt-6-luna", max_input_tokens: null }],
      [{ ...chatModel, base_model: null, max_input_tokens: 64000 }]
    );

    expect(merged[0]?.max_input_tokens).toBe(64000);
  });
});

describe("modelConfigurationRequest", () => {
  it("sends the fields a save takes and none that only the API returns", () => {
    const request = modelConfigurationRequest({
      ...chatModel,
      id: 7,
      display_name: "My Model",
      starter_display_name: "GPT-6 Luna",
      vendor: "OpenAI",
    });

    expect(request.display_name).toBe("My Model");
    expect(Object.keys(request).sort()).toEqual([
      "base_model",
      "display_name",
      "is_enabled",
      "is_router",
      "max_input_tokens",
      "name",
      "reasoning_effort_default",
      "reasoning_effort_max",
      "supports_chat",
      "supports_decisions",
      "supports_image_input",
      "supports_reasoning",
      "supports_stt",
      "supports_tts",
      "temperature_default",
    ]);
  });
});

describe("withFetchedModels", () => {
  it("replaces earlier image candidates when a fetch finds none", () => {
    const prev: {
      model_configurations: ModelConfiguration[];
      image_model_candidates?: ImageModelCandidate[];
    } = {
      model_configurations: [],
      image_model_candidates: [
        { name: "team-images", base_model: "gpt-image-1" },
      ],
    };

    const next = withFetchedModels<typeof prev>([chatModel])(prev);

    expect(next.image_model_candidates).toEqual([]);
    expect(next.model_configurations.map((m) => m.name)).toEqual([
      "gpt-6-luna",
    ]);
  });

  it("drops a staged connection of a candidate the fetch no longer lists", () => {
    const prev: {
      model_configurations: ModelConfiguration[];
      image_model_candidates?: ImageModelCandidate[];
      image_model_changes?: Record<string, ImageModelChange>;
    } = {
      model_configurations: [],
      image_model_candidates: [
        { name: "team-images", base_model: "gpt-image-1" },
      ],
      image_model_changes: {
        "team-images": { isEnabled: true },
        "dall-e-3": { isEnabled: false },
      },
    };

    const next = withFetchedModels<typeof prev>([chatModel])(prev);

    expect(next.image_model_changes).toEqual({
      "dall-e-3": { isEnabled: false },
    });
  });
});
