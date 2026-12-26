import type { DefaultModel } from "@onyx-ai/shared/api";
import type { ComponentType } from "react";
import { modelTitle } from "@/lib/languageModels/names";
import type { IconFunctionComponent } from "@opal/types";
import { SvgCpu } from "@opal/icons";
import { MinimalAgent } from "@/lib/agents/types";
import {
  AGGREGATOR_PROVIDERS,
  CUSTOM_CONFIG_OVERRIDES,
  DEFAULT_ENTRY,
  MODEL_ICON_MAP,
  PROVIDERS,
} from "@/lib/languageModels/constants";
import { CustomModal } from "@/sections/modals/languageModels/lazyModals";
import type {
  LLMProviderFormProps,
  LLMProviderPurpose,
  LLMProviderDescriptor,
  LLMProviderView,
  ModelConfiguration,
  ProviderEntry,
} from "@/lib/languageModels/types";
import { LlmDescriptor } from "@/lib/hooks";

/**
 * Find the provider that owns a given model configuration.
 *
 * `llm_provider.name` has no unique constraint, so two providers can share a
 * display name. Matching a provider by name and then posting its id sends the
 * wrong `provider_id` whenever the first name match is not the row that owns
 * the model. `model_configuration.id` is a primary key, so it always is.
 */
export function findProviderOwningModelConfig<
  T extends { id: number; model_configurations: ModelConfiguration[] },
>(
  llmProviders: T[] | undefined,
  modelConfigurationId: number | null | undefined
): T | undefined {
  if (modelConfigurationId == null) return undefined;
  return llmProviders?.find((provider) =>
    provider.model_configurations.some((mc) => mc.id === modelConfigurationId)
  );
}

export function hasVisibleLLMModel(
  llmProviders: LLMProviderDescriptor[] | undefined
): boolean {
  return (
    llmProviders?.some((provider) =>
      provider.model_configurations.some((model) => model.is_enabled)
    ) ?? false
  );
}

export function getFinalLLM(
  llmProviders: LLMProviderDescriptor[],
  agent: MinimalAgent | null,
  currentLlm: LlmDescriptor | null,
  defaultText?: DefaultModel | null
): [string, string] {
  const defaultProvider = defaultText
    ? llmProviders.find((p) => p.id === defaultText.provider_id)
    : llmProviders.find((p) =>
        p.model_configurations.some((m) => m.is_enabled)
      );

  let provider = defaultProvider?.provider || "";
  let model =
    defaultText?.model_name ||
    defaultProvider?.model_configurations.find((m) => m.is_enabled)?.name ||
    "";

  if (agent) {
    if (agent.default_model_configuration_id != null) {
      for (const p of llmProviders) {
        const mc = p.model_configurations.find(
          (m) => m.id === agent.default_model_configuration_id
        );
        if (mc) {
          provider = p.provider;
          model = mc.name;
          break;
        }
      }
    }
  }

  if (currentLlm) {
    provider = currentLlm.provider || provider;
    model = currentLlm.modelName || model;
  }

  return [provider, model];
}

export function getProviderOverrideForAgent(
  activeAgent: MinimalAgent,
  llmProviders: LLMProviderDescriptor[]
): LlmDescriptor | null {
  if (activeAgent.default_model_configuration_id != null) {
    for (const provider of llmProviders) {
      const mc = provider.model_configurations.find(
        (m) => m.id === activeAgent.default_model_configuration_id
      );
      if (mc) {
        return {
          name: provider.name ?? "",
          provider: provider.provider,
          modelName: mc.name,
          modelConfigurationId: mc.id,
        };
      }
    }
  }

  return null;
}

export const structureValue = (
  name: string,
  provider: string,
  modelName: string,
  modelConfigurationId?: number | null
) => {
  const base = `${name}__${provider}__${modelName}`;
  // "mc:" marks the segment as an id so legacy model names that happen to
  // contain "__<digits>" can never be misread as one.
  return modelConfigurationId != null
    ? `${base}__mc:${modelConfigurationId}`
    : base;
};

export const parseLlmDescriptor = (value: string): LlmDescriptor => {
  const parts = value.split("__");
  const displayName = parts[0];
  if (displayName === undefined) {
    return { name: "Unknown", provider: "", modelName: "" };
  }

  // The id is always the marked last segment; everything between the provider
  // and it belongs to the model name, which may itself contain "__".
  const last = parts[parts.length - 1];
  const hasId =
    parts.length >= 4 && last !== undefined && /^mc:\d+$/.test(last);
  const modelName = parts.slice(2, hasId ? -1 : undefined).join("__");

  return {
    name: displayName,
    provider: parts[1] ?? "",
    modelName,
    modelConfigurationId: hasId ? parseInt(last!.slice(3), 10) : undefined,
  };
};

export const findModelInModelConfigurations = (
  modelConfigurations: ModelConfiguration[],
  modelName: string
): ModelConfiguration | null => {
  return modelConfigurations.find((m) => m.name === modelName) || null;
};

export const findModelConfiguration = (
  llmProviders: LLMProviderDescriptor[],
  modelName: string,
  providerName: string | null = null
): ModelConfiguration | null => {
  if (providerName) {
    const provider = llmProviders.find((p) => p.name === providerName);
    return provider
      ? findModelInModelConfigurations(provider.model_configurations, modelName)
      : null;
  }

  for (const provider of llmProviders) {
    const modelConfiguration = findModelInModelConfigurations(
      provider.model_configurations,
      modelName
    );
    if (modelConfiguration) {
      return modelConfiguration;
    }
  }

  return null;
};

export const modelSupportsImageInput = (
  llmProviders: LLMProviderDescriptor[],
  modelName: string,
  providerName: string | null = null
): boolean => {
  const modelConfiguration = findModelConfiguration(
    llmProviders,
    modelName,
    providerName
  );
  return modelConfiguration?.supports_image_input || false;
};

export function getDisplayName(
  agent: MinimalAgent,
  llmProviders: LLMProviderDescriptor[]
): string | undefined {
  if (agent.default_model_configuration_id == null) return undefined;
  for (const p of llmProviders ?? []) {
    const mc = p.model_configurations.find(
      (m) => m.id === agent.default_model_configuration_id
    );
    if (mc) return modelTitle(mc);
  }
  return undefined;
}

export function getProvider(
  providerName: string,
  existingProvider?: LLMProviderView
): ProviderEntry {
  const entry = PROVIDERS[providerName] ?? {
    ...DEFAULT_ENTRY,
    productName: providerName,
    companyName: providerName,
  };

  // An empty custom_config carries no signal of origin. Only a non-empty map
  // marks a provider created via the custom form.
  const customConfig = existingProvider?.custom_config;
  if (
    customConfig != null &&
    Object.keys(customConfig).length > 0 &&
    CUSTOM_CONFIG_OVERRIDES.has(providerName)
  ) {
    return { ...entry, Modal: CustomModal };
  }

  return entry;
}

/**
 * Model-aware icon resolver that checks both provider name and model name
 * to pick the most specific icon (e.g. Claude icon for a Bedrock Claude model).
 */
export function getModelIcon(
  providerName: string,
  modelName?: string
): IconFunctionComponent {
  const lowerProviderName = providerName.toLowerCase();

  // For aggregator providers, prioritise showing the vendor icon based on model name
  if (AGGREGATOR_PROVIDERS.has(lowerProviderName) && modelName) {
    const lowerModelName = modelName.toLowerCase();
    for (const [key, icon] of Object.entries(MODEL_ICON_MAP)) {
      if (lowerModelName.includes(key)) {
        return icon;
      }
    }
  }

  // Check if provider name directly matches an icon
  if (lowerProviderName in MODEL_ICON_MAP) {
    const icon = MODEL_ICON_MAP[lowerProviderName];
    if (icon) {
      return icon;
    }
  }

  if (modelName) {
    const lowerModelName = modelName.toLowerCase();
    for (const [key, icon] of Object.entries(MODEL_ICON_MAP)) {
      if (lowerModelName.includes(key)) {
        return icon;
      }
    }
  }

  // Fallback to CPU icon if no matches
  return SvgCpu;
}

/** A provider row's section; an older backend sends none, so it reads as
 *  chat. */
export function providerPurpose(provider: {
  purpose?: LLMProviderPurpose;
}): LLMProviderPurpose {
  return provider.purpose ?? "chat";
}

/**
 * The product name a provider shows in a section: its voice or decision
 * product, else `productName` (the main one).
 */
export function sectionProductName(
  entry: ProviderEntry,
  productName: string,
  purpose: LLMProviderPurpose
): string {
  const sectionName =
    purpose === "voice"
      ? entry.voiceProductName
      : purpose === "decision"
        ? entry.decisionProductName
        : undefined;
  return sectionName || productName;
}

/**
 * Whether a row of `purpose` holds every model its type offers: the type's
 * one merged provider (OpenAI's chat row, Zoom's voice row).
 */
export function holdsAllModels(
  providerName: string,
  purpose: LLMProviderPurpose
): boolean {
  return getProvider(providerName).mergedPurpose === purpose;
}

/**
 * The modal that edits a provider row, or adds one, for its section: the
 * type's decision or voice modal for those sections, else its own modal
 * (which a custom-config row overrides with CustomModal).
 */
export function getProviderModal(
  providerName: string,
  purpose: LLMProviderPurpose,
  existingProvider?: LLMProviderView
): ComponentType<LLMProviderFormProps> {
  const entry = getProvider(providerName, existingProvider);
  if (purpose === "decision") return entry.DecisionModal ?? entry.Modal;
  if (purpose === "voice") return entry.VoiceModal ?? entry.Modal;
  return entry.Modal;
}
