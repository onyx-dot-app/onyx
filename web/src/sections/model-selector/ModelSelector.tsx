"use client";

import { modelTitle } from "@/lib/languageModels/names";
import React, { useState, useRef } from "react";
import { useTranslations } from "next-intl";
import { Popover, SelectButton } from "@opal/components";
import { getModelIcon } from "@/lib/languageModels/utils";
import { SvgSparkle } from "@opal/icons";
import { GLOBAL_DEFAULT_LLM_OPTION } from "@/lib/languageModels/options";
import { useSettings } from "@/lib/settings/hooks";
import {
  useLanguageModels,
  useLanguageModelsForAgent,
} from "@/lib/languageModels/hooks";
import ModelSelectorContent, {
  ReasoningManager,
  TemperatureManager,
  useModelDetailManagers,
} from "@/sections/model-selector/ModelSelectorContent";
import type {
  LLMOption,
  ModelOptionProvider,
  ModelPaging,
} from "@/lib/languageModels/types";

export interface ModelSelectorProps {
  /** The currently selected model, identified by model_configuration_id. */
  value: number | null;
  onChange: (option: LLMOption) => void;
  /** Limits the built-in provider list to models available to this agent. */
  agentId?: number;
  providerOptions?: ModelOptionProvider[];
  /** Pages in the models a host-supplied `providerOptions` list left out.
   *  Ignored when the selector fetches its own list, which pages itself. */
  modelPaging?: ModelPaging;
  includeDisabledModels?: boolean;
  requiresImageInput?: boolean;

  /**
   * Custom trigger element. When omitted the default SelectButton (icon +
   * display name) is rendered.
   */
  renderTrigger?: () => React.ReactNode;

  /**
   * When provided, a temperature slider is shown in the per-model detail
   * pane (gated on user.preferences.temperature_override_enabled).
   */
  temperatureManager?: TemperatureManager;

  /**
   * When provided, the reasoning-level slider in the per-model detail pane is
   * enabled for models that report supports_reasoning, disabled otherwise.
   */
  reasoningManager?: ReasoningManager;

  disabled?: boolean;
  /**
   * When true, a "Global Default Model" entry is prepended to the list.
   * Selecting it calls onChange with GLOBAL_DEFAULT_LLM_OPTION
   * (modelConfigurationId === null), which callers should treat as "clear."
   */
  includeGlobalDefault?: boolean;
  /** Which side of the trigger the popover prefers to open on. */
  side?: "top" | "bottom" | "left" | "right";
}

export default function ModelSelector({
  value,
  onChange,
  agentId,
  providerOptions,
  modelPaging: modelPagingProp,
  includeDisabledModels = false,
  requiresImageInput,
  renderTrigger,
  temperatureManager,
  reasoningManager,
  disabled = false,
  includeGlobalDefault = false,
  side = "top",
}: ModelSelectorProps) {
  const t = useTranslations("chat.modelSelector");
  // Unscoped by default. Callers must supply agentId or providerOptions when
  // the host has an agent context.
  // The list stays defined even before it arrives, so the child never sees
  // undefined and never falls through to its own agent-scoped list.
  const {
    llmProviders: fetchedProviderOptions,
    defaultText,
    isLoading: providersLoading,
    modelPaging: fetchedModelPaging,
  } = useLanguageModelsForAgent(agentId);
  const {
    llmProviders: globalProviderOptions,
    defaultText: globalDefaultText,
  } = useLanguageModels();
  const {
    model_routing_enabled: modelRoutingEnabled,
    model_routing_model_configuration_id: routingModelId,
  } = useSettings();
  const llmProviders = providerOptions ?? fetchedProviderOptions ?? [];
  const isLoading = providerOptions === undefined && providersLoading;
  const [open, setOpen] = useState(false);
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  function resolveCurrentOption() {
    if (value == null || !llmProviders) return null;
    const provider = llmProviders.find((p) =>
      p.model_configurations.some((m) => m.id === value)
    );
    const mc = provider?.model_configurations.find((m) => m.id === value);
    if (!provider || !mc) return null;
    return {
      provider: provider.provider,
      modelName: mc.name,
      displayName: modelTitle(mc),
    };
  }
  const currentOption = resolveCurrentOption();

  function resolveDefaultModelOption() {
    if (!defaultText || !llmProviders) return null;
    const provider = llmProviders.find((p) => p.id === defaultText.provider_id);
    const mc = provider?.model_configurations.find(
      (m) => m.name === defaultText.model_name
    );
    if (!mc || !provider) return null;
    return {
      provider: provider.provider,
      modelName: mc.name,
      displayName: modelTitle(mc),
    };
  }
  const defaultModelOption = resolveDefaultModelOption();

  const effectiveOption = currentOption ?? defaultModelOption;
  const isAutoSelected: boolean =
    (modelRoutingEnabled ?? false) &&
    routingModelId != null &&
    value === routingModelId;
  const currentDisplayName: string = isAutoSelected
    ? t("autoItem.label")
    : (effectiveOption?.displayName ?? t("trigger.noSelection.label"));
  function resolveGlobalDefaultDisplayName() {
    if (!globalDefaultText || !globalProviderOptions) return null;
    const provider = globalProviderOptions.find(
      (option) => option.id === globalDefaultText.provider_id
    );
    return (() => {
      const model = provider?.model_configurations.find(
        (candidate) => candidate.name === globalDefaultText.model_name
      );
      return model ? modelTitle(model) : null;
    })();
  }
  const globalDefaultDisplayName = resolveGlobalDefaultDisplayName();

  function isSelected(option: LLMOption) {
    if (option === GLOBAL_DEFAULT_LLM_OPTION) return value === null;
    return option.modelConfigurationId != null
      ? option.modelConfigurationId === value
      : option.provider === currentOption?.provider &&
          option.modelName === currentOption?.modelName;
  }

  function handleSelect(option: LLMOption) {
    onChange(option);
    setOpen(false);
  }

  const modelDetail = useModelDetailManagers(
    temperatureManager,
    reasoningManager
  );

  const triggerIcon = isAutoSelected
    ? SvgSparkle
    : effectiveOption
      ? getModelIcon(effectiveOption.provider, effectiveOption.modelName)
      : getModelIcon("", "");

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <div data-testid="llm-popover-trigger">
        <Popover.Trigger asChild disabled={disabled}>
          {renderTrigger ? (
            renderTrigger()
          ) : (
            <SelectButton chevron disabled={disabled} icon={triggerIcon}>
              {currentDisplayName}
            </SelectButton>
          )}
        </Popover.Trigger>
      </div>

      <Popover.Content
        side={side}
        align="end"
        // Reaches past the trigger so the row content lines up with its own.
        alignOffset={-4}
        width={70}
        sticky="partial"
      >
        <ModelSelectorContent
          currentModelName={currentOption?.modelName}
          providerOptions={llmProviders}
          modelPaging={
            providerOptions === undefined ? fetchedModelPaging : modelPagingProp
          }
          isLoading={isLoading}
          includeDisabledModels={includeDisabledModels}
          requiresImageInput={requiresImageInput}
          onSelect={handleSelect}
          isSelected={isSelected}
          includeGlobalDefault={includeGlobalDefault}
          globalDefaultDisplayName={globalDefaultDisplayName}
          scrollContainerRef={scrollContainerRef}
          modelDetail={modelDetail}
          onDetailSelect={onChange}
        />
      </Popover.Content>
    </Popover>
  );
}
