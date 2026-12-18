"use client";

import { useIsPresent } from "motion/react";
import { useState, useMemo, useRef, useEffect } from "react";
import { useTranslations } from "next-intl";
import { getModelIcon } from "@/lib/languageModels/utils";
import { Button, Popover, Divider, Tooltip } from "@opal/components";
import { SvgPlusCircle, SvgSparkle, SvgX } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { cn } from "@opal/utils";
import { useSettings } from "@/lib/settings/hooks";
import { buildLlmOptions, llmOptionKey } from "@/lib/languageModels/options";
import { useLanguageModelsForCurrentAgent } from "@/lib/languageModels/hooks";
import ModelSelectorContent, {
  ReasoningManager,
  TemperatureManager,
  useModelDetailManagers,
} from "@/sections/model-selector/ModelSelectorContent";
import type { LLMOption } from "@/lib/languageModels/types";

export const MAX_MODELS = 3;

export interface SelectedModel {
  name: string;
  provider: string;
  modelName: string;
  /** Unique id of the model configuration; disambiguates same-named models across providers. */
  modelConfigurationId: number | null;
  displayName: string;
}

export interface MultiModelSelectorProps {
  selectedModels: SelectedModel[];
  onAdd: (model: SelectedModel) => void;
  onRemove: (index: number) => void;
  onReplace: (index: number, model: SelectedModel) => void;
  /** See ModelSelectorProps. Powers the per-model detail pane. */
  temperatureManager?: TemperatureManager;
  reasoningManager?: ReasoningManager;
  /** Shows the models, but no button opens a list or removes a model. */
  disabled?: boolean;
  /** Why the row is disabled, shown on hover. */
  disabledTooltip?: string;
}

/** Floating UI virtual element behind Radix's virtualRef; `contextElement` gets the scroll, resize and layout observers. */
interface PopoverAnchor {
  getBoundingClientRect(): DOMRect;
  readonly contextElement?: Element;
}

export default function MultiModelSelector({
  selectedModels,
  onAdd,
  onRemove,
  onReplace,
  temperatureManager,
  reasoningManager,
  disabled = false,
  disabledTooltip,
}: MultiModelSelectorProps) {
  const t = useTranslations("chat.modelSelector");
  const [open, setOpen] = useState(false);
  // The pill whose switch list is open; null for the add list.
  const [replacingIndex, setReplacingIndex] = useState<number | null>(null);
  // Remounts the content per open, so a menu opened over another starts on its list.
  const [menuKey, setMenuKey] = useState(0);
  // A removal unmounts the content with no exit animation; the next open resets it.
  const [closedByRemoval, setClosedByRemoval] = useState<boolean>(false);
  const isPresent = useIsPresent();
  const rowRef = useRef<HTMLDivElement>(null);
  // The opener's rect frozen at open: a pick can move or unmount the opener
  // (pills prepend, + hides at max, a replaced pill remounts) while the menu fades.
  // Only a window resize while open re-measures it, since that reflows the row.
  const openerRef = useRef<HTMLElement | null>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const openerRectRef = useRef<DOMRect>(new DOMRect());
  const anchorRef = useRef<PopoverAnchor>({
    getBoundingClientRect: () => openerRectRef.current,
  });

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- remeasures the opener on window resize while the model picker is open
  useEffect(() => {
    if (!open) return;
    const remeasure = () => {
      const opener = openerRef.current;
      if (opener?.isConnected)
        openerRectRef.current = opener.getBoundingClientRect();
    };
    window.addEventListener("resize", remeasure);
    return () => window.removeEventListener("resize", remeasure);
  }, [open]);

  const settings = useSettings();
  const multiModelAllowed = settings.multi_model_chat_enabled ?? true;
  const routingEnabled: boolean =
    (settings.model_routing_enabled ?? false) &&
    settings.model_routing_model_configuration_id != null;
  const routingModelId: number | null | undefined =
    settings.model_routing_model_configuration_id;

  const modelDetail = useModelDetailManagers(
    temperatureManager,
    reasoningManager
  );

  // Mirror the data source used by `ModelSelectorContent` so the selector is
  // disabled precisely when the popover would render "No models found".
  const { llmProviders, isLoading } = useLanguageModelsForCurrentAgent();
  const noModelsToSelect = useMemo(
    () => !isLoading && buildLlmOptions(llmProviders).length === 0,
    [isLoading, llmProviders]
  );

  const isMultiModel = selectedModels.length > 1;
  const canAdd: boolean =
    multiModelAllowed && selectedModels.length < MAX_MODELS;

  // Container-level tooltip carries only the disabled reason. The add button
  // labels itself, so an enabled row shows no tooltip outside the button.
  const selectorTooltip = noModelsToSelect
    ? t("multiModel.noModels.tooltip")
    : disabled
      ? disabledTooltip
      : undefined;

  const selectedKeys = useMemo(
    () => new Set(selectedModels.map(llmOptionKey)),
    [selectedModels]
  );

  const replacingModel: SelectedModel | undefined =
    replacingIndex === null ? undefined : selectedModels[replacingIndex];
  const replacingKey: string | null = replacingModel
    ? llmOptionKey(replacingModel)
    : null;

  const isSelected = (option: LLMOption) => {
    const key = llmOptionKey(option);
    if (replacingIndex !== null) return key === replacingKey;
    return selectedKeys.has(key);
  };

  // The switch list cannot pick a model another pill already shows.
  const isDisabled = (option: LLMOption) => {
    const key = llmOptionKey(option);
    const selected: boolean = selectedKeys.has(key);
    if (replacingIndex !== null) return selected && key !== replacingKey;
    return !selected && !canAdd;
  };

  const toSelectedModel = (option: LLMOption): SelectedModel => ({
    name: option.name,
    provider: option.provider,
    modelName: option.modelName,
    modelConfigurationId: option.modelConfigurationId ?? null,
    displayName: option.displayName,
  });

  const handleOpenChange = (nextOpen: boolean) => {
    if (nextOpen && noModelsToSelect) return;
    setOpen(nextOpen);
    if (!nextOpen) setReplacingIndex(null);
  };

  const handleSelect = (option: LLMOption) => {
    // The content still takes clicks while it fades out after a pick.
    if (!open) return;
    const key = llmOptionKey(option);

    if (replacingIndex !== null) {
      if (key !== replacingKey)
        onReplace(replacingIndex, toSelectedModel(option));
      handleOpenChange(false);
      return;
    }

    const existingIndex = selectedModels.findIndex(
      (m) => llmOptionKey(m) === key
    );
    if (existingIndex >= 0) {
      // The sole model stays: single-model chat always needs one.
      if (!isMultiModel) return;
      onRemove(existingIndex);
    } else {
      if (!canAdd) return;
      onAdd(toSelectedModel(option));
    }
    handleOpenChange(false);
  };

  const openPicker = (element: HTMLElement, index: number | null) => {
    // `pointer-events-none` only blocks the mouse; guard the keyboard path too.
    if (noModelsToSelect) return;
    if (open && replacingIndex === index) {
      handleOpenChange(false);
      return;
    }
    openerRef.current = element;
    const focused = document.activeElement;
    returnFocusRef.current =
      focused instanceof HTMLElement &&
      focused !== document.body &&
      !rowRef.current?.contains(focused)
        ? focused
        : null;
    openerRectRef.current = element.getBoundingClientRect();
    anchorRef.current = {
      getBoundingClientRect: () => openerRectRef.current,
      contextElement: rowRef.current ?? undefined,
    };
    setReplacingIndex(index);
    setMenuKey((key) => key + 1);
    setClosedByRemoval(false);
    setOpen(true);
  };

  const removeModel = (index: number) => {
    setClosedByRemoval(true);
    handleOpenChange(false);
    onRemove(index);
  };

  const isRemoveIcon = (pill: Element, target: EventTarget | null): boolean => {
    if (!isMultiModel) return false;
    const icons = pill.querySelectorAll(".interactive-foreground-icon");
    const lastIcon = icons[icons.length - 1];
    return !!lastIcon && target instanceof Node && lastIcon.contains(target);
  };

  // Radix Popover runs its outside-pointerdown dismissal at the document click,
  // after a + or pill onClick opened its menu; the row's buttons own their close instead.
  const keepOpenForRowButton = (
    event: CustomEvent<{ originalEvent: Event }>
  ) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const button = target.closest("button");
    if (!button || !rowRef.current?.contains(button)) return;
    event.preventDefault();
  };

  // With no Popover.Trigger, Radix returns focus nowhere when the menu
  // closes. Give it back unless the user already moved it.
  const returnFocus = (event: Event) => {
    const target = returnFocusRef.current;
    if (!target?.isConnected || document.activeElement !== document.body) {
      return;
    }
    event.preventDefault();
    target.focus();
  };

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <Tooltip tooltip={selectorTooltip} side="top">
        <div
          ref={rowRef}
          data-testid="model-selector"
          aria-disabled={noModelsToSelect || disabled || undefined}
          className={cn(
            "flex items-center justify-end gap-1 p-1",
            (noModelsToSelect || disabled) &&
              "cursor-not-allowed select-none [&>*]:pointer-events-none",
            noModelsToSelect && "opacity-50"
          )}
        >
          {canAdd && (
            <Button
              disabled={disabled}
              data-model-picker-open={
                isPresent && open && replacingIndex === null ? "" : undefined
              }
              prominence="tertiary"
              icon={SvgPlusCircle}
              interaction={
                isPresent && open && replacingIndex === null
                  ? "hover"
                  : undefined
              }
              tooltip={t("multiModel.addModelButton.label")}
              aria-label={t("multiModel.addModelButton.label")}
              onClick={(e: React.MouseEvent<HTMLElement>) =>
                openPicker(e.currentTarget, null)
              }
            />
          )}

          {selectedModels.length > 0 && (
            <>
              {canAdd && (
                <Divider
                  orientation="vertical"
                  paddingParallel={2}
                  paddingPerpendicular={0}
                />
              )}
              <div className="flex items-center gap-1 shrink-0">
                {selectedModels.map((model, index) => {
                  const isAutoModel: boolean =
                    routingEnabled &&
                    model.modelConfigurationId === routingModelId;
                  const ProviderIcon: IconFunctionComponent = isAutoModel
                    ? SvgSparkle
                    : getModelIcon(model.provider, model.modelName);

                  return (
                    <div
                      key={llmOptionKey(model)}
                      data-model-picker-open={
                        isPresent && open && replacingIndex === index
                          ? ""
                          : undefined
                      }
                      data-model-picker-pill={
                        isPresent && index === 0 ? "" : undefined
                      }
                      className="flex items-center gap-1"
                    >
                      {index > 0 && (
                        <Divider
                          orientation="vertical"
                          paddingParallel={2}
                          paddingPerpendicular={0}
                        />
                      )}
                      <Button
                        disabled={disabled}
                        prominence="tertiary"
                        icon={ProviderIcon}
                        rightIcon={isMultiModel ? SvgX : undefined}
                        interaction={
                          isPresent && open && replacingIndex === index
                            ? "hover"
                            : undefined
                        }
                        onClick={(e: React.MouseEvent<HTMLElement>) => {
                          if (isRemoveIcon(e.currentTarget, e.target)) {
                            removeModel(index);
                            return;
                          }
                          openPicker(e.currentTarget, index);
                        }}
                      >
                        {isAutoModel ? t("autoItem.label") : model.displayName}
                      </Button>
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </div>
      </Tooltip>
      <Popover.Anchor virtualRef={anchorRef} />

      {!closedByRemoval && (
        <Popover.Content
          side="top"
          align="end"
          width={70}
          onInteractOutside={keepOpenForRowButton}
          onCloseAutoFocus={returnFocus}
        >
          <ModelSelectorContent
            key={menuKey}
            onSelect={handleSelect}
            isSelected={isSelected}
            isDisabled={isDisabled}
            modelDetail={modelDetail}
          />
        </Popover.Content>
      )}
    </Popover>
  );
}
