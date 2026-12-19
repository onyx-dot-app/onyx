"use client";

import {
  useState,
  useMemo,
  useRef,
  useEffect,
  useCallback,
  useId,
} from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  LineItemButton,
  Text,
  useDropdownViews,
  type DropdownCustom,
  type DropdownItem,
  type DropdownView,
  type DropdownViews,
} from "@opal/components";
import {
  SvgBarChart,
  SvgCheck,
  SvgChevronLeft,
  SvgCode,
  SvgSliders,
  SvgSparkle,
  SvgThermometer,
} from "@opal/icons";
import { cn } from "@opal/utils";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { Disabled, Hoverable } from "@opal/core";
import {
  GLOBAL_DEFAULT_LLM_OPTION,
  buildLlmOptions,
  groupLlmOptions,
  llmOptionKey,
} from "@/lib/languageModels/options";
import { ReasoningEffortOverride } from "@/lib/languageModels/types";
import {
  ALL_REASONING_STOPS,
  PaneSlider,
  SettingRow,
  UNSET_REASONING_STOP,
  cappedReasoningStop,
  formatContextWindow,
  maxReasoningStop,
  minReasoningStop,
  reasoningStopIndex,
} from "@/sections/model-selector/setting-controls";
import { useLanguageModelsForCurrentAgent } from "@/lib/languageModels/hooks";
import { useProviderNames } from "@/lib/languageModels/useProviderNames";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import type {
  LLMOption,
  ModelOptionProvider,
  ModelPaging,
} from "@/lib/languageModels/types";

/** Pause after the last keystroke before the unloaded models are searched. */
const SERVER_SEARCH_DEBOUNCE_MS = 300;
/** Max automatic pagination fetches when visible rows fit without scrolling. */
const AUTOFILL_CAP = 5;
/** Max height of the model list scroll region. */
const LIST_MAX_HEIGHT = "20rem";
let nextDetailInstanceId = 0;

export interface TemperatureManager {
  temperature: number;
  updateTemperature: (value: number) => void;
  /** Active model's cap: one session temperature, validated against it on save. */
  maxTemperature: number;
  /** True only when an override was set locally or is stored on the session. */
  hasTemperatureOverride: boolean;
}

export interface ReasoningManager {
  reasoningEffort: ReasoningEffortOverride | null;
  updateReasoningEffort: (effort: ReasoningEffortOverride | null) => void;
}

/** Managers powering the per-model detail pane. A manager is absent when the
 * host offers no such control, or an admin withheld it; either way its row
 * does not render. Capability limits disable a row instead. */
export interface ModelDetailManagers {
  temperature?: TemperatureManager;
  reasoning?: ReasoningManager;
}

/**
 * Builds the detail-pane managers for a selector host. Each block is gated by
 * an admin setting: temperature on user.preferences.temperature_override_enabled
 * (a merge of the workspace setting and an unused per-user column), reasoning on
 * the workspace setting directly. The result is undefined when no block would
 * render, which also hides the drill-in affordance.
 */
export function useModelDetailManagers(
  temperatureManager?: TemperatureManager,
  reasoningManager?: ReasoningManager
): ModelDetailManagers | undefined {
  const { user } = useUser();
  const settings = useSettings();
  const temperatureOverrideEnabled =
    user?.preferences?.temperature_override_enabled;
  // Fail closed while the settings fetch is in flight: the placeholder says
  // enabled, which would flash the control into a workspace that withheld
  // it. Temperature fails closed here too, by way of an undefined user.
  const reasoningOverrideEnabled =
    !settings.isLoading && (settings.reasoning_override_enabled ?? true);
  return useMemo(() => {
    const temperature =
      temperatureManager && temperatureOverrideEnabled
        ? temperatureManager
        : undefined;
    const reasoning =
      reasoningManager && reasoningOverrideEnabled
        ? reasoningManager
        : undefined;
    return temperature || reasoning ? { temperature, reasoning } : undefined;
  }, [
    temperatureManager,
    reasoningManager,
    temperatureOverrideEnabled,
    reasoningOverrideEnabled,
  ]);
}

/** Where the slider parks on open: the session's own choice, else the admin
 *  default, else the user's own default, bounded by the session's cap. */
function initialTemperature(
  option: LLMOption,
  manager: TemperatureManager | undefined,
  userTemperatureDefault: number | null
): number {
  const sessionTemperature = manager?.temperature ?? 0.5;
  return Math.min(
    manager?.hasTemperatureOverride
      ? sessionTemperature
      : (option.temperatureDefault ??
          userTemperatureDefault ??
          sessionTemperature),
    manager?.maxTemperature ?? 2
  );
}

function EmptyIconSlot(props: IconProps) {
  return <div {...(props as any)} />;
}

function SelectedCheckIcon(props: IconProps) {
  return (
    <SvgCheck
      {...props}
      className={cn(props.className, "text-action-selection-05")}
    />
  );
}

/** Left icon slot for selectable rows: a blue check, or reserved space. */
function selectionIcon(selected: boolean): IconFunctionComponent {
  return selected ? SelectedCheckIcon : EmptyIconSlot;
}

interface ModelDetailPaneProps {
  option: LLMOption;
  managers: ModelDetailManagers;
  onClose: () => void;
}

function ModelDetailPane({ option, managers, onClose }: ModelDetailPaneProps) {
  const t = useTranslations("chat.modelSelector");
  const tCommon = useTranslations("common");
  const views = useDropdownViews();
  const { user } = useUser();
  const paneRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    paneRef.current
      ?.querySelector<HTMLButtonElement>("button")
      ?.focus({ preventScroll: true });
  }, []);

  useEffect(() => onClose, [onClose]);
  // Backend pins temperature to 1 (or omits it) for reasoning models, so
  // the slider is locked at 1.
  const temperatureManager = managers.temperature;
  const reasoningManager = managers.reasoning;
  const temperatureEnabled = !option.supportsReasoning && !!temperatureManager;
  const capabilityStop = maxReasoningStop(option.supportedReasoningEfforts);
  // Models that always reason omit "off", so the slider needs a floor as well
  // as a ceiling.
  const minSupportedStop = minReasoningStop(option.supportedReasoningEfforts);
  // The admin cap further limits which stops users may request, but a stale cap
  // below the floor still leaves the floor selectable.
  const cappedStop = cappedReasoningStop(
    capabilityStop,
    option.reasoningEffortMax
  );
  const maxSupportedStop =
    capabilityStop >= 0 ? Math.max(minSupportedStop, cappedStop) : cappedStop;
  // A reasoning model with no supported levels takes no effort parameter at
  // all (e.g. o1-mini), so the row stays disabled.
  const reasoningEnabled =
    option.supportsReasoning && !!reasoningManager && maxSupportedStop >= 0;

  // The slider spans all stops for uniform geometry and clamps input to the
  // supported band, flooring even below an admin cap the model can't honor.
  const clampStop = (stop: number) =>
    Math.max(minSupportedStop, Math.min(stop, maxSupportedStop));

  // temperature is always concrete, so the override flag decides when the
  // admin default applies.
  const [localTemperature, setLocalTemperature] = useState(() =>
    initialTemperature(
      option,
      temperatureManager,
      user?.preferences.temperature_default ?? null
    )
  );
  // A stored level the model doesn't support (e.g. xhigh after switching
  // models) displays clamped to the highest supported stop.
  const storedStop = reasoningStopIndex(
    reasoningManager?.reasoningEffort ??
      option.reasoningEffortDefault ??
      user?.preferences.reasoning_effort_default
  );
  const [localEffortStop, setLocalEffortStop] = useState(
    clampStop(storedStop >= 0 ? storedStop : UNSET_REASONING_STOP)
  );

  const displayTemperature = temperatureEnabled ? localTemperature : 1;
  const reasoningStopLabels = {
    off: t("reasoningLevel.off.label"),
    low: t("reasoningLevel.low.label"),
    medium: t("reasoningLevel.medium.label"),
    high: t("reasoningLevel.high.label"),
    xhigh: t("reasoningLevel.xhigh.label"),
  } satisfies Record<ReasoningEffortOverride, string>;
  const effortLabel =
    reasoningStopLabels[ALL_REASONING_STOPS[localEffortStop] ?? "medium"];

  const maxTemperature = temperatureManager?.maxTemperature ?? 2;
  const temperatureFraction =
    maxTemperature > 0 ? displayTemperature / maxTemperature : 0;
  let temperatureAnchor = 1;
  if (temperatureFraction < 1 / 3) temperatureAnchor = 0;
  else if (temperatureFraction > 2 / 3) temperatureAnchor = 2;

  const contextLabel =
    option.maxInputTokens != null && option.maxInputTokens > 0
      ? formatContextWindow(option.maxInputTokens)
      : null;

  return (
    <div ref={paneRef} className="flex w-full flex-col gap-1">
      <div className="flex flex-row items-center gap-1 p-1">
        <Button
          icon={SvgChevronLeft}
          prominence="tertiary"
          size="sm"
          aria-label={tCommon("backButton.label")}
          onClick={() => views.pop()}
        />
        <div className="flex min-w-0 flex-1 flex-row items-baseline justify-between gap-2">
          <Text
            font="main-ui-body"
            color="text-02"
            wordWrap="whitespace-nowrap"
          >
            {option.displayName}
          </Text>
          <div className="min-w-0 truncate">
            <Text font="secondary-body" color="text-02">
              {option.modelName}
            </Text>
          </div>
        </div>
      </div>

      <SettingRow
        icon={SvgCode}
        title={t("contextWindow.row.title")}
        value={contextLabel ?? "—"}
        valueTooltip={
          contextLabel ? undefined : t("contextWindow.unknown.tooltip")
        }
        caption={t("contextWindow.row.caption")}
      />

      {/* A row is absent when an admin withheld the control, and greyed
          when the model cannot honour it. Greying the former would claim
          the model does not support a setting it does. */}
      {temperatureManager && (
        <SettingRow
          icon={SvgThermometer}
          title={t("temperature.row.title")}
          value={displayTemperature.toFixed(1)}
          caption={t("temperature.row.caption")}
          disabled={!temperatureEnabled}
          disabledTooltip={t("unsupportedSetting.tooltip")}
        >
          <PaneSlider
            value={displayTemperature}
            min={0}
            max={maxTemperature}
            step={0.01}
            disabled={!temperatureEnabled}
            onValueChange={setLocalTemperature}
            onValueCommit={(value) =>
              temperatureManager?.updateTemperature(value)
            }
          />
          <div className="flex flex-row items-center justify-between">
            {[
              t("temperature.deterministic.label"),
              t("temperature.balanced.label"),
              t("temperature.creative.label"),
            ].map((label, index) => (
              <Text
                key={label}
                font="figure-small-value"
                color={index === temperatureAnchor ? "text-04" : "text-02"}
              >
                {label}
              </Text>
            ))}
          </div>
        </SettingRow>
      )}

      {reasoningManager && (
        <SettingRow
          icon={SvgBarChart}
          title={t("reasoningLevel.row.title")}
          value={effortLabel}
          caption={t("reasoningLevel.row.caption")}
          disabled={!reasoningEnabled}
          disabledTooltip={t("unsupportedSetting.tooltip")}
        >
          <PaneSlider
            value={localEffortStop}
            min={0}
            max={ALL_REASONING_STOPS.length - 1}
            step={1}
            disabled={!reasoningEnabled}
            onValueChange={(value) => setLocalEffortStop(clampStop(value))}
            onValueCommit={(value) => {
              const effort = ALL_REASONING_STOPS[clampStop(value)];
              if (effort) reasoningManager?.updateReasoningEffort(effort);
            }}
          />
          <div className="relative h-4 w-full">
            {ALL_REASONING_STOPS.map((stop, index) => {
              const lastStop = ALL_REASONING_STOPS.length - 1;
              return (
                <div
                  key={stop}
                  className={cn(
                    "absolute top-0",
                    // rtl: the Radix slider mirrors, so labels position
                    // from the inline start and negate their shift.
                    index === lastStop
                      ? "-translate-x-full rtl:translate-x-full"
                      : index > 0 && "-translate-x-1/2 rtl:translate-x-1/2"
                  )}
                  style={{ insetInlineStart: `${(index / lastStop) * 100}%` }}
                >
                  <Disabled
                    disabled={
                      reasoningEnabled &&
                      (index < minSupportedStop || index > maxSupportedStop)
                    }
                    tooltip={
                      index < minSupportedStop || index > capabilityStop
                        ? t("unsupportedSetting.tooltip")
                        : t("adminLimitedSetting.tooltip")
                    }
                    tooltipSide="top"
                  >
                    <Text
                      font="figure-small-value"
                      color={
                        reasoningEnabled && index === localEffortStop
                          ? "text-04"
                          : "text-02"
                      }
                      wordWrap="whitespace-nowrap"
                    >
                      {reasoningStopLabels[stop]}
                    </Text>
                  </Disabled>
                </div>
              );
            })}
          </div>
        </SettingRow>
      )}
    </div>
  );
}

function ModelRowSettingsButton({
  option,
  disabled,
  onOpenDetail,
}: {
  option: LLMOption;
  disabled?: boolean;
  onOpenDetail: (option: LLMOption, views: DropdownViews) => void;
}) {
  const t = useTranslations("chat.modelSelector");
  const views = useDropdownViews();
  return (
    <Hoverable.Item group="model-row" variant="appear-on-hover">
      <Button
        disabled={disabled}
        icon={SvgSliders}
        prominence="tertiary"
        size="sm"
        aria-label={t("modelSettingsButton.ariaLabel", {
          model: option.displayName,
        })}
        tooltip={t("modelSettingsButton.tooltip")}
        onClick={(e) => {
          e.stopPropagation();
          onOpenDetail(option, views);
        }}
      />
    </Hoverable.Item>
  );
}

function buildDetailView(
  option: LLMOption,
  managers: ModelDetailManagers,
  onClose: () => void
): DropdownView {
  return {
    key: "detail",
    // Size the detail pane to its content so it only scrolls when the
    // viewport itself constrains the dropdown card.
    maxHeight: "none",
    items: [
      {
        kind: "custom",
        id: `detail-${llmOptionKey(option)}`,
        keepOpen: true,
        render: ({ props }) => (
          <div {...props}>
            <ModelDetailPane
              option={option}
              managers={managers}
              onClose={onClose}
            />
          </div>
        ),
      },
    ],
  };
}

const EMPTY_SELECTED_VALUES: ReadonlySet<string> = new Set();

export interface ModelSelectorContentProps {
  currentModelName?: string;
  providerOptions?: ModelOptionProvider[];
  /**
   * Set by a host that fetches `providerOptions` itself, to report that the
   * fetch is still in flight. An empty list then reads as "not here yet"
   * instead of "no models".
   */
  isLoading?: boolean;
  /** Set by a host that fetches `providerOptions` itself, so a truncated
   *  provider loads more on scroll and is searched on the server. */
  modelPaging?: ModelPaging;
  includeDisabledModels?: boolean;
  requiresImageInput?: boolean;
  onSelect: (option: LLMOption) => void;
  isSelected: (option: LLMOption) => boolean;
  isDisabled?: (option: LLMOption) => boolean;
  /** When true, a "Global Default Model" entry is prepended to the list. */
  includeGlobalDefault?: boolean;
  /** The global default label supplied by a host with explicit provider data. */
  globalDefaultDisplayName?: string | null;
  /** When provided, model rows gain a drill-in settings pane. */
  modelDetail?: ModelDetailManagers;
  /** Opening a model's settings also selects it. Hosts pass their select
   *  action WITHOUT closing the dropdown, so the pane stays visible. */
  onDetailSelect?: (option: LLMOption) => void;
}

export default function ModelSelectorContent({
  currentModelName,
  providerOptions,
  isLoading: isLoadingProp = false,
  modelPaging: modelPagingProp,
  includeDisabledModels = false,
  requiresImageInput,
  onSelect,
  isSelected,
  isDisabled,
  includeGlobalDefault = false,
  globalDefaultDisplayName: globalDefaultDisplayNameProp,
  modelDetail,
  onDetailSelect,
}: ModelSelectorContentProps) {
  const t = useTranslations("chat.modelSelector");
  const {
    hide_provider_grouping: hideProviderGrouping,
    model_routing_enabled: modelRoutingEnabled,
    model_routing_model_configuration_id: routingModelId,
  } = useSettings();
  const pickerId = useId();
  const [detailState, setDetailState] = useState<{
    option: LLMOption;
    instanceId: number;
    onClose: () => void;
  } | null>(null);
  const detailOption = detailState?.option ?? null;
  const {
    llmProviders: currentAgentProviderOptions,
    isLoading: currentAgentProvidersLoading,
    modelPaging: currentAgentModelPaging,
  } = useLanguageModelsForCurrentAgent();
  const llmProviders = providerOptions ?? currentAgentProviderOptions;
  const isLoading =
    isLoadingProp ||
    (providerOptions === undefined && currentAgentProvidersLoading);
  const modelPaging =
    providerOptions === undefined ? currentAgentModelPaging : modelPagingProp;
  const [searchQuery, setSearchQuery] = useState("");

  const providerNames = useProviderNames();
  const llmOptions = useMemo(
    () =>
      buildLlmOptions(
        llmProviders,
        currentModelName,
        includeDisabledModels,
        providerNames
      ),
    [llmProviders, currentModelName, includeDisabledModels, providerNames]
  );

  // "Auto" selects the admin-configured router; router rows never list.
  const autoOption = useMemo<LLMOption | undefined>(() => {
    if (!modelRoutingEnabled || routingModelId == null) return undefined;
    const backing: LLMOption | undefined = llmOptions.find(
      (opt) => opt.modelConfigurationId === routingModelId
    );
    if (!backing) return undefined;
    return { ...backing, displayName: t("autoItem.label"), isAuto: true };
  }, [llmOptions, modelRoutingEnabled, routingModelId, t]);

  const baseOptions = useMemo(() => {
    let result = llmOptions.filter((opt) => !opt.isRouter);
    if (requiresImageInput) {
      result = result.filter((opt) => opt.supportsImageInput);
    }
    return result;
  }, [llmOptions, requiresImageInput]);

  const groupedOptions = useMemo(
    () => groupLlmOptions(baseOptions),
    [baseOptions]
  );

  const trimmedQuery = searchQuery.trim();
  const hasLocalMatch = useMemo(() => {
    if (!trimmedQuery) return true;
    const query = trimmedQuery.toLowerCase();
    return baseOptions.some(
      (opt) =>
        opt.displayName.toLowerCase().includes(query) ||
        opt.modelName.toLowerCase().includes(query) ||
        (opt.vendor && opt.vendor.toLowerCase().includes(query))
    );
  }, [baseOptions, trimmedQuery]);

  // A lone group needs no header, and an admin can drop them workspace-wide.
  const showFlatList = hideProviderGrouping || groupedOptions.length === 1;
  const isLoadingMore = !isLoading && (modelPaging?.isLoading ?? false);

  const pageableProviderIds = useMemo(
    () => [
      ...new Set(
        groupedOptions.flatMap((group) =>
          group.options.flatMap((option) => option.providerId ?? [])
        )
      ),
    ],
    [groupedOptions]
  );

  // Server search only when nothing loaded matches. The query is remembered so
  // a merged page, which changes `modelPaging`, does not re-run it. A skipped
  // search stays unremembered and retries once the page load settles.
  const lastServerSearchRef = useRef("");
  useEffect(() => {
    if (!trimmedQuery || !modelPaging?.hasMore || hasLocalMatch) {
      return;
    }
    if (lastServerSearchRef.current === trimmedQuery) return;
    const handle = setTimeout(() => {
      modelPaging
        .search(trimmedQuery)
        .then((searched) => {
          if (searched) lastServerSearchRef.current = trimmedQuery;
        })
        .catch(console.error);
    }, SERVER_SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [trimmedQuery, modelPaging, hasLocalMatch]);

  const getOpenScrollContainer = useCallback(() => {
    const escapedId =
      typeof CSS !== "undefined" && typeof CSS.escape === "function"
        ? CSS.escape(pickerId)
        : pickerId.replaceAll('"', '\\"');
    const searchInput = document.querySelector<HTMLElement>(
      `[data-model-picker-id="${escapedId}"]`
    );
    return (
      searchInput
        ?.closest<HTMLElement>('.opal-dropdown[data-state="open"]')
        ?.querySelector<HTMLElement>(".opal-dropdown-scroll") ?? null
    );
  }, [pickerId]);

  const loadNextWindow = useCallback(() => {
    if (!modelPaging || modelPaging.isLoading || detailOption) return;
    if (trimmedQuery) {
      if (
        lastServerSearchRef.current === trimmedQuery &&
        modelPaging.searchHasMore
      ) {
        modelPaging.loadMoreSearch().catch(console.error);
      }
      return;
    }
    if (modelPaging.hasMore) {
      let providerIds = pageableProviderIds;
      if (!showFlatList) {
        const container = getOpenScrollContainer();
        if (container) {
          const expandedTitles = new Set(
            Array.from(
              container.querySelectorAll<HTMLElement>('[role="group"]')
            )
              .filter(
                (el) =>
                  el
                    .querySelector("[aria-expanded]")
                    ?.getAttribute("aria-expanded") !== "false"
              )
              .map((el) => el.getAttribute("aria-label"))
              .filter((label): label is string => Boolean(label))
          );
          if (expandedTitles.size > 0) {
            const expandedProviderIds = [
              ...new Set(
                groupedOptions
                  .filter((group) => expandedTitles.has(group.displayName))
                  .flatMap((group) =>
                    group.options.flatMap((option) => option.providerId ?? [])
                  )
              ),
            ];
            if (expandedProviderIds.length > 0) {
              const expandedSet = new Set(expandedProviderIds);
              providerIds = [
                ...expandedProviderIds,
                ...pageableProviderIds.filter((id) => !expandedSet.has(id)),
              ];
            }
          }
        }
      }
      modelPaging.loadMore(providerIds).catch(console.error);
    }
  }, [
    modelPaging,
    detailOption,
    trimmedQuery,
    pageableProviderIds,
    showFlatList,
    getOpenScrollContainer,
    groupedOptions,
  ]);

  // A page whose visible rows fit the box never scrolls, so onReachEnd cannot
  // fire. Autofill up to AUTOFILL_CAP windows until the list overflows.
  const autofillCountRef = useRef(0);
  const pageableKey = pageableProviderIds.join(",");
  useEffect(() => {
    autofillCountRef.current = 0;
  }, [pageableKey, trimmedQuery]);
  useEffect(() => {
    if (
      !modelPaging ||
      isLoading ||
      modelPaging.isLoading ||
      detailOption ||
      autofillCountRef.current >= AUTOFILL_CAP
    ) {
      return;
    }
    const container = getOpenScrollContainer();
    if (!container || container.scrollHeight > container.clientHeight + 1) {
      return;
    }
    autofillCountRef.current += 1;
    loadNextWindow();
  }, [
    modelPaging,
    isLoading,
    detailOption,
    getOpenScrollContainer,
    loadNextWindow,
    baseOptions.length,
  ]);

  const openDetail = useCallback(
    (option: LLMOption, views: DropdownViews) => {
      if (!modelDetail) return;
      onDetailSelect?.(option);
      const instanceId = ++nextDetailInstanceId;
      const onClose = () => {
        setDetailState((prev) =>
          prev?.instanceId === instanceId ? null : prev
        );
      };
      setDetailState({ option, instanceId, onClose });
      views.push(buildDetailView(option, modelDetail, onClose));
    },
    [modelDetail, onDetailSelect]
  );

  const buildModelRow = (option: LLMOption): DropdownCustom => {
    const selected = isSelected(option);
    const disabled = isDisabled?.(option) ?? false;

    // Skip the model-id description when it would just repeat the display name.
    const description: string | undefined = option.isAuto
      ? t("autoItem.description")
      : option.modelName !== option.displayName
        ? option.modelName
        : undefined;

    const keywords = [
      option.displayName,
      option.modelName,
      ...(option.vendor ? [option.vendor] : []),
    ];

    return {
      kind: "custom",
      id: llmOptionKey(option),
      selected,
      disabled,
      pinned: option.isAuto || undefined,
      keywords,
      // Hosts own closing on pick (e.g. sole selected row in add list stays open).
      keepOpen: true,
      onActivate: () => onSelect(option),
      onSecondary: modelDetail
        ? (views) => openDetail(option, views)
        : undefined,
      render: ({ highlighted, props }) => (
        <Hoverable.Root group="model-row">
          <LineItemButton
            presentational
            font="main-ui-action"
            selectVariant="select-heavy"
            state={selected ? "selected" : "empty"}
            interaction={highlighted ? "hover" : "rest"}
            disabled={disabled}
            icon={
              option.isAuto && !selected ? SvgSparkle : selectionIcon(selected)
            }
            title={option.displayName}
            description={description}
            rightChildren={
              modelDetail ? (
                <ModelRowSettingsButton
                  option={option}
                  disabled={disabled}
                  onOpenDetail={openDetail}
                />
              ) : null
            }
            rounding={2}
            {...props}
          />
        </Hoverable.Root>
      ),
    };
  };

  const items: DropdownItem[] = [];

  if (includeGlobalDefault && !isLoading) {
    const selected = isSelected(GLOBAL_DEFAULT_LLM_OPTION);
    items.push({
      kind: "custom",
      id: "global-default",
      selected,
      pinned: true,
      keywords: [
        GLOBAL_DEFAULT_LLM_OPTION.displayName,
        ...(globalDefaultDisplayNameProp ? [globalDefaultDisplayNameProp] : []),
      ],
      keepOpen: true,
      onActivate: () => onSelect(GLOBAL_DEFAULT_LLM_OPTION),
      render: ({ highlighted, props }) => (
        <LineItemButton
          presentational
          font="main-ui-action"
          selectVariant="select-heavy"
          state={selected ? "selected" : "empty"}
          interaction={highlighted ? "hover" : "rest"}
          icon={selectionIcon(selected)}
          title={GLOBAL_DEFAULT_LLM_OPTION.displayName}
          description={globalDefaultDisplayNameProp ?? undefined}
          rounding={2}
          {...props}
        />
      ),
    });
  }

  if (autoOption && !requiresImageInput && !isLoading) {
    items.push(buildModelRow(autoOption));
  }

  if (!isLoading) {
    if (showFlatList) {
      const flatRows = groupedOptions
        .flatMap((group) => group.options)
        .map(buildModelRow);
      if (items.length > 0 && flatRows.length > 0) {
        items.push({ kind: "group", items: flatRows });
      } else {
        items.push(...flatRows);
      }
    } else {
      for (const group of groupedOptions) {
        items.push({
          kind: "group",
          title: group.displayName,
          foldable: true,
          items: group.options.map(buildModelRow),
        });
      }
    }
  }

  if (isLoadingMore) {
    items.push({
      kind: "custom",
      id: "loading-more",
      disabled: true,
      pinned: true,
      render: ({ props }) => (
        <div {...props} className="px-2 py-1">
          <Text font="secondary-body" color="text-03">
            {t("list.loadingMore.text")}
          </Text>
        </div>
      ),
    });
  }

  const views = useMemo<Record<string, DropdownView> | undefined>(() => {
    if (!detailState || !modelDetail) return undefined;
    return {
      detail: buildDetailView(
        detailState.option,
        modelDetail,
        detailState.onClose
      ),
    };
  }, [detailState, modelDetail]);

  return (
    <Dropdown.Data
      label={t("searchInput.placeholder")}
      items={items}
      values={EMPTY_SELECTED_VALUES}
      closeOnSelect={false}
      onSelect={() => {}}
      search={{
        placeholder: t("searchInput.placeholder"),
        onChange: setSearchQuery,
        "data-testid": "model-selector-search",
        "data-model-picker-id": pickerId,
      }}
      maxHeight={LIST_MAX_HEIGHT}
      emptyText={isLoading ? t("list.loading.text") : t("list.empty.text")}
      noMatchText={t("list.empty.text")}
      onReachEnd={modelPaging && !detailOption ? loadNextWindow : undefined}
      views={views}
    />
  );
}
