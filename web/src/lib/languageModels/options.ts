import type { DefaultModel } from "@onyx-ai/shared/api";
import type { FunctionComponent } from "react";
import { modelTitle } from "@/lib/languageModels/names";
import type {
  SelectDivider,
  SelectOption,
  SelectOptions,
} from "@opal/components";
import type { IconProps } from "@opal/types";
import {
  getModelIcon,
  getProvider,
  parseLlmDescriptor,
} from "@/lib/languageModels/utils";
import type { ProviderNames } from "@/lib/languageModels/useProviderNames";
import { AGGREGATOR_PROVIDERS } from "@/lib/languageModels/svc";
import type {
  FilterModelConfigurationsOptions,
  LLMOption,
  LLMOptionGroup,
  LLMProviderDescriptor,
  ModelOptionProvider,
  ReasoningEffortOverride,
  ProviderEntry,
} from "@/lib/languageModels/types";
import type { ModelCapability } from "@/lib/languageModels/capabilities";

/**
 * Sentinel option representing "no explicit model — use the global default."
 * Identified by modelConfigurationId === null and an empty modelName.
 * Callers that support this option (e.g. AgentEditorPage) pass it back via
 * onChange; the handler should treat modelConfigurationId === null as "clear."
 */
export const GLOBAL_DEFAULT_LLM_OPTION: LLMOption = {
  name: "",
  provider: "",
  providerDisplayName: "",
  modelName: "",
  modelConfigurationId: null,
  displayName: "Global Default",
  vendor: null,
};

/**
 * Stable identity key for a selectable model. Prefers the unique model
 * configuration id; the provider + model name fallback can collide when two
 * providers expose a model with the same name, so it is only used for
 * options that were never persisted (no id).
 */
export function llmOptionKey(option: {
  provider: string;
  modelName: string;
  modelConfigurationId?: number | null;
}): string {
  return option.modelConfigurationId != null
    ? `mc:${option.modelConfigurationId}`
    : `${option.provider}:${option.modelName}`;
}

/**
 * Flattens an array of provider descriptors into a deduplicated list of
 * selectable model options. Disabled models require an existing selection or
 * an explicit admin opt-in.
 */
/** Whether a model has any of `capabilities`. */
export function hasModelCapability(
  mc: ModelOptionProvider["model_configurations"][number],
  capabilities: readonly ModelCapability[]
): boolean {
  const canChat = mc.supports_chat !== false;
  return capabilities.some((capability) => {
    switch (capability) {
      case "chat":
        return canChat;
      case "vision":
        return canChat && mc.supports_image_input === true;
      case "decision":
        return mc.supports_decisions === true;
      case "image":
        return mc.supports_image_generation === true;
      case "stt":
        return mc.supports_stt === true;
      case "tts":
        return mc.supports_tts === true;
    }
  });
}

/** `useProviderNames()`: a provider entry's names as the UI shows them. */
export type ProviderNamesResolver = (entry: ProviderEntry) => ProviderNames;

/**
 * Pass `providerNames` wherever the options are shown, so a provider whose
 * names are copy (custom, OpenAI-compatible) is labelled in the user's
 * language.
 */
export function buildLlmOptions(
  llmProviders: ModelOptionProvider[] | undefined,
  currentModelName?: string,
  includeDisabledModels = false,
  providerNames?: ProviderNamesResolver,
  capabilities: readonly ModelCapability[] = ["chat"]
): LLMOption[] {
  if (!llmProviders) return [];

  const seenKeys = new Set<string>();
  const options: LLMOption[] = [];

  // The custom provider types share a product name, so an unnamed one is
  // labelled by its description to keep its model group apart.
  function unnamedProviderLabel(providerKey: string): string {
    const entry = getProvider(providerKey);
    const names = providerNames ? providerNames(entry) : entry;
    return entry.copyKey ? names.companyName : names.productName;
  }

  llmProviders.forEach((llmProvider) => {
    llmProvider.model_configurations
      .filter(
        (mc) =>
          hasModelCapability(mc, capabilities) &&
          (includeDisabledModels ||
            mc.is_enabled ||
            mc.name === currentModelName)
      )
      .forEach((mc) => {
        const key =
          mc.id != null ? `id:${mc.id}` : `${llmProvider.provider}:${mc.name}`;
        if (seenKeys.has(key)) return;
        seenKeys.add(key);

        options.push({
          name: llmProvider.name ?? "",
          provider: llmProvider.provider,
          providerId: llmProvider.id,
          providerDisplayName:
            llmProvider.name || unnamedProviderLabel(llmProvider.provider),
          modelName: mc.name,
          modelConfigurationId: mc.id ?? null,
          displayName: modelTitle(mc),
          vendor: mc.vendor || null,
          maxInputTokens: mc.max_input_tokens,
          region: mc.region || null,
          version: mc.version || null,
          supportsReasoning: mc.supports_reasoning || false,
          supportedReasoningEfforts: mc.supported_reasoning_efforts,
          reasoningEffortMax: mc.reasoning_effort_max,
          reasoningEffortDefault: mc.reasoning_effort_default,
          temperatureDefault: mc.temperature_default,
          supportsImageInput: mc.supports_image_input || false,
          isRouter: mc.is_router || false,
        });
      });
  });

  return options;
}

/**
 * Model identifier → provider slug map for icon resolution. Indexes by both
 * raw model name ("gpt-6-luna") and display name ("GPT-6 Luna") so it resolves for
 * both live streaming and history reload, where only one of the two is known.
 */
export function buildModelProviderLookup(
  llmProviders: LLMProviderDescriptor[] | undefined
): Map<string, string> {
  const map = new Map<string, string>();
  for (const opt of buildLlmOptions(llmProviders)) {
    map.set(opt.modelName, opt.provider);
    map.set(opt.displayName, opt.provider);
  }
  return map;
}

/**
 * Groups a flat list of model options by provider, treating aggregator
 * providers (e.g. Bedrock) as sub-grouped by vendor. Groups are sorted
 * alphabetically by display name.
 */
export function groupLlmOptions(
  filteredOptions: LLMOption[]
): LLMOptionGroup[] {
  const groups = new Map<string, Omit<LLMOptionGroup, "key">>();

  filteredOptions.forEach((option) => {
    const provider = option.provider.toLowerCase();
    const isAggregator = AGGREGATOR_PROVIDERS.has(provider);
    const instanceKey = (
      option.name || option.providerDisplayName
    ).toLowerCase();
    const groupKey =
      isAggregator && option.vendor
        ? `${instanceKey}/${option.vendor.toLowerCase()}`
        : instanceKey;

    if (!groups.has(groupKey)) {
      let displayName: string;
      if (isAggregator && option.vendor) {
        // vendor arrives display-cased from the backend (e.g. "OpenAI", "xAI")
        displayName = `${option.providerDisplayName}/${option.vendor}`;
      } else {
        displayName = option.providerDisplayName;
      }
      groups.set(groupKey, {
        displayName,
        options: [],
        Icon: getModelIcon(provider),
      });
    }

    groups.get(groupKey)!.options.push(option);
  });

  const sortedKeys = Array.from(groups.keys()).sort((a, b) =>
    groups.get(a)!.displayName.localeCompare(groups.get(b)!.displayName)
  );

  return sortedKeys.map((key) => {
    const group = groups.get(key)!;
    return {
      key,
      displayName: group.displayName,
      options: group.options,
      Icon: group.Icon,
    };
  });
}

/**
 * Resolves a `{ provider, modelName }` pair to its `model_configuration_id`,
 * or `null` if not found. Used at callsites where the current selection is
 * tracked as a descriptor rather than a stable ID.
 */
export function findModelConfigId(
  llmProviders: ModelOptionProvider[] | undefined,
  provider: string,
  modelName: string
): number | null {
  if (!llmProviders) return null;
  for (const p of llmProviders) {
    if (p.provider !== provider) continue;
    const mc = p.model_configurations.find((m) => m.name === modelName);
    if (mc?.id != null) return mc.id;
  }
  return null;
}

/**
 * The model configuration that a saved model value names, when the model is
 * turned on. Null for a model that is turned off or gone.
 */
export function findSavedModelConfigId(
  llmProviders: ModelOptionProvider[] | undefined,
  savedValue: string
): number | null {
  if (!llmProviders) return null;
  const saved = parseLlmDescriptor(savedValue);
  const typeMatches = llmProviders.filter(
    (provider) => provider.provider === saved.provider
  );
  const ordered = [
    ...typeMatches.filter((provider) => (provider.name ?? "") === saved.name),
    ...typeMatches.filter((provider) => (provider.name ?? "") !== saved.name),
  ];
  for (const provider of saved.modelConfigurationId != null
    ? llmProviders
    : ordered) {
    const model = provider.model_configurations.find((config) =>
      saved.modelConfigurationId != null
        ? config.id === saved.modelConfigurationId
        : config.name === saved.modelName
    );
    if (model) return model.is_enabled ? (model.id ?? null) : null;
  }
  return null;
}

/** The option behind a `model_configuration_id`, disabled models included. */
export function findLlmOptionById(
  llmProviders: ModelOptionProvider[] | undefined,
  modelConfigurationId: number | null
): LLMOption | null {
  if (modelConfigurationId === null) return null;
  return (
    buildLlmOptions(llmProviders, undefined, true, undefined, [
      "chat",
      "decision",
      "image",
    ]).find((option) => option.modelConfigurationId === modelConfigurationId) ??
    null
  );
}

/**
 * Display name of a workspace default (`default_text`, `default_vision`)
 * as the selector shows it, for a "Global Default" row's description.
 * Keyed on provider id: names are not unique.
 */
export function findDefaultModelDisplayName(
  llmProviders: ModelOptionProvider[] | undefined,
  defaultModel: DefaultModel | null
): string | null {
  if (!defaultModel) return null;
  const provider = llmProviders?.find((p) => p.id === defaultModel.provider_id);
  const model = provider?.model_configurations.find(
    (mc) => mc.name === defaultModel.model_name
  );
  return model ? modelTitle(model) : null;
}

/**
 * Trims each provider's model list for a picker, dropping providers left
 * empty. Models an admin disabled never show, except the current value (`keep`). The pure counterpart of the chat picker's own filtering, for a
 * dumb select that renders whatever it is given.
 */
export function filterModelConfigurations<T extends ModelOptionProvider>(
  providers: T[],
  {
    keep = null,
    capabilities = ["chat"],
  }: FilterModelConfigurationsOptions = {}
): T[] {
  // The current value stays listed even when hidden or when it no longer
  // reads images; it must still be the right kind of model.
  const keptCapabilities = capabilities.map(
    (capability): ModelCapability =>
      capability === "vision" ? "chat" : capability
  );
  return providers
    .map((provider) => ({
      ...provider,
      model_configurations: provider.model_configurations.filter((mc) =>
        keep !== null && mc.id === keep
          ? hasModelCapability(mc, keptCapabilities)
          : mc.is_enabled && hasModelCapability(mc, capabilities)
      ),
    }))
    .filter((provider) => provider.model_configurations.length > 0);
}

/** A model configuration id as an `InputSingleSelect` value; null is empty. */
export function toSelectValue(modelConfigurationId: number | null): string {
  return modelConfigurationId === null ? "" : String(modelConfigurationId);
}

/** The inverse of `toSelectValue`; empty and junk map to null. */
export function fromSelectValue(value: string): number | null {
  if (value === "") return null;
  const id = Number(value);
  return Number.isInteger(id) ? id : null;
}

export interface BuildModelSelectOptionsOptions {
  /** Label each model with its provider, including in search results. */
  showProviderName?: boolean;
  /** Offer models with any of these capabilities. Defaults to chat models. */
  capabilities?: readonly ModelCapability[];
  /**
   * Group models under a foldable divider per provider (aggregators split
   * per vendor, as the chat picker does). Grouping applies only when the
   * models left after the capability filter come from two or more providers:
   * a single provider's models come flat. An admin can hide grouping
   * workspace-wide. Defaults to true.
   */
  grouped?: boolean;
  /** `useProviderNames()`, for the provider group titles. */
  providerNames?: ProviderNamesResolver;
}

/**
 * The given providers' models with any of `capabilities`, as Opal options,
 * each model a row with its icon. A provider with no such model is left out.
 * Visibility is not filtered here; callers trim the list first. A model
 * without a configuration id cannot be chosen by id, so it is left out.
 */
export function buildModelSelectOptions(
  providers: ModelOptionProvider[],
  {
    grouped = true,
    showProviderName = false,
    providerNames,
    capabilities = ["chat"],
  }: BuildModelSelectOptionsOptions = {}
): SelectOptions {
  const llmOptions = buildLlmOptions(
    providers,
    undefined,
    true,
    providerNames,
    capabilities
  ).filter((option) => option.modelConfigurationId != null);
  const providerCount = new Set(llmOptions.map((option) => option.providerId))
    .size;
  const dividers: SelectDivider[] = groupLlmOptions(llmOptions)
    .map((group) => ({
      title: group.displayName,
      foldable: true,
      options: group.options.flatMap((option): SelectOption[] =>
        option.modelConfigurationId == null
          ? []
          : [
              {
                value: String(option.modelConfigurationId),
                title: option.displayName,
                suffix: showProviderName
                  ? option.providerDisplayName
                  : undefined,
                // The raw model name is what admins type, and what a server
                // name search matched, so it must also match here.
                keywords: showProviderName
                  ? [option.modelName, option.providerDisplayName]
                  : [option.modelName],
                icon: getModelIcon(option.provider, option.modelName),
              },
            ]
      ),
    }))
    .filter((divider) => divider.options.length > 0);
  if (grouped && providerCount > 1) return dividers;
  return dividers.flatMap((divider) => divider.options);
}
