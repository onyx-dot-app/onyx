"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useState, useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { useAdminLanguageModels } from "@/lib/languageModels/hooks";
import { DropdownLoader } from "@opal/loaders";
import {
  Content,
  InputHorizontal,
  toast,
  useErrorToast,
  Section,
} from "@opal/layouts";
import { Divider, InputSwitch, Card } from "@opal/components";
import { Disabled } from "@opal/core";
import { SettingsLayouts } from "@opal/layouts";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { getProvider } from "@/lib/languageModels/utils";
import {
  refreshLlmProviderCaches,
  setDefaultLlmModelAndRefresh,
} from "@/lib/languageModels/cache";
import { updateModelRouting } from "@/lib/languageModels/svc";
import { buildLlmOptions, groupLlmOptions } from "@/lib/languageModels/options";
import { findProviderOwningModelConfig } from "@/lib/languageModels/utils";
import {
  filterModelConfigurations,
  findLlmOptionById,
} from "@/lib/languageModels/options";
import { useSettings } from "@/lib/settings/hooks";
import { updateAdminSettings } from "@/lib/settings/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import { LLMProviderView } from "@/lib/languageModels/types";
import CostOverridesPanel from "@/views/admin/CostOverridesPanel";
import { useUser } from "@/providers/UserProvider";
import { useVoiceProviders } from "@/lib/voice/hooks";
import { DefaultVoiceModelSetting } from "@/lib/voice/components";
import {
  ChatNamingModelSetting,
  SearchSelectionModelSetting,
} from "@/views/admin/ChatTaskModelSettings";
import { DefaultImageModelSetting } from "@/lib/imageGeneration/components";
import { useImageGenerationConfigs } from "@/lib/imageGeneration/hooks";

// Settings toggles that gate per-chat model controls in the model picker.
type ChatControlKey =
  | "reasoning_override_enabled"
  | "temperature_override_enabled";

const route = ADMIN_ROUTES.LLM_MODELS;

// ============================================================================
// LanguageModelsPage — main page component
// ============================================================================

export default function LanguageModelsPage() {
  const t = useTranslations("admin.languageModels");
  const adminRouteTitle = useAdminRouteTitle();
  const { mutate } = useSWRConfig();
  const settings = useSettings();
  // Optimistic value while the save is in flight. It also locks the switch so
  // a second click cannot resubmit the stale stored value.
  const [pendingHideGrouping, setPendingHideGrouping] = useState<
    boolean | null
  >(null);
  const [pendingRoutingEnabled, setPendingRoutingEnabled] = useState<
    boolean | null
  >(null);
  // The router being saved, wrapped so clearing it (id null) still counts.
  const [pendingRoutingTarget, setPendingRoutingTarget] = useState<{
    id: number | null;
  } | null>(null);
  const [pendingChatControls, setPendingChatControls] = useState<
    Partial<Record<ChatControlKey, boolean>>
  >({});
  const {
    llmProviders: existingLlmProviders,
    defaultText,
    modelPaging,
  } = useAdminLanguageModels();
  const { configs: imageConfigs } = useImageGenerationConfigs();
  // Voice providers need full admin access; others see the section disabled.
  const { isAdmin } = useUser();
  const tVoice = useTranslations("admin.voice");
  const { providers: voiceProviders, isLoading: voiceLoading } =
    useVoiceProviders(isAdmin);
  // While loading, the section stays enabled rather than flash disabled.
  const hasVoiceModels =
    voiceLoading || voiceProviders.some((p) => !!p.api_key);
  // While loading, the sections stay enabled rather than flash disabled.
  const hasImageModels = imageConfigs?.length !== 0;

  // Hide the toggle unless the selector would group: several providers, or
  // one aggregator provider whose models span several vendors.
  const hasProviderGrouping = useMemo(
    () => groupLlmOptions(buildLlmOptions(existingLlmProviders)).length > 1,
    [existingLlmProviders]
  );

  // Includes hidden and persona-restricted routers, unlike the paged listings.
  const {
    data: routerProviders,
    error: routerProvidersError,
    mutate: mutateRouterProviders,
  } = useSWR<LLMProviderView[]>(
    SWR_KEYS.llmRouterModels,
    async (url: string) => {
      const providers = await errorHandlingFetcher<LLMProviderView[]>(url);
      return providers.map((provider) => ({
        ...provider,
        model_configurations: provider.model_configurations.map((mc) => ({
          ...mc,
          effectiveDisplayName:
            mc.custom_display_name || mc.display_name || mc.name,
        })),
      }));
    }
  );

  const routerProvidersLoading =
    routerProviders === undefined && !routerProvidersError;
  useErrorToast(routerProvidersError, {
    id: "router-models-load-failed",
    message: t("modelRouting.target.error"),
    retry: {
      label: t("modelRouting.target.retry"),
      onRetry: () => void mutateRouterProviders(),
    },
  });

  // Resolve the current default to a model_configuration_id for the select
  const defaultModelConfigId = useMemo(() => {
    if (!defaultText || !existingLlmProviders) return null;
    const provider = existingLlmProviders.find(
      (p) => p.id === defaultText.provider_id
    );
    return (
      provider?.model_configurations.find(
        (m) => m.name === defaultText.model_name
      )?.id ?? null
    );
  }, [defaultText, existingLlmProviders]);

  const chatProviders = (existingLlmProviders ?? []).filter(
    (provider) => !getProvider(provider.provider).decisionOnly
  );
  const hasProviders = chatProviders.length > 0;

  async function handleDefaultModelChange(compositeValue: string) {
    const separatorIndex = compositeValue.indexOf(":");
    const providerId = Number(compositeValue.slice(0, separatorIndex));
    const modelName = compositeValue.slice(separatorIndex + 1);
    await setDefaultLlmModelAndRefresh(providerId, modelName, mutate);
  }

  async function handleHideProviderGroupingChange(checked: boolean) {
    if (pendingHideGrouping !== null) return;
    setPendingHideGrouping(checked);
    try {
      await updateAdminSettings({ hide_provider_grouping: checked });
      await mutate(SWR_KEYS.settings);
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("toasts.settingsUpdateFailed")
      );
    } finally {
      setPendingHideGrouping(null);
    }
  }

  async function handleChatControlChange(
    key: ChatControlKey,
    checked: boolean
  ) {
    if (pendingChatControls[key] !== undefined) return;
    setPendingChatControls((prev) => ({ ...prev, [key]: checked }));
    try {
      await updateAdminSettings({ [key]: checked });
      await mutate(SWR_KEYS.settings);
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("toasts.settingsUpdateFailed")
      );
    } finally {
      setPendingChatControls((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
    }
  }

  const routingEnabled =
    pendingRoutingEnabled ?? settings.model_routing_enabled ?? false;
  // Auto Mode needs a router. Turning it off stays possible, so a router
  // removed after the fact cannot lock it on.
  const noRouterModels = routerProviders?.length === 0;
  // Turning Auto Mode on waits for a router list that has one. Turning it
  // off stays possible, so a router removed after the fact cannot lock it on.
  const routersUnknown =
    routerProviders === undefined || !!routerProvidersError;
  const autoModeLocked = (routersUnknown || noRouterModels) && !routingEnabled;
  const routingTargetId: number | null = pendingRoutingTarget
    ? pendingRoutingTarget.id
    : (settings.model_routing_model_configuration_id ?? null);
  // On without a router that exists (none chosen, cleared, or deleted since):
  // the chat picker offers no Auto option, so the admin is told.
  const routingTargetMissing =
    routingEnabled &&
    routerProviders !== undefined &&
    !routerProviders.some((provider) =>
      provider.model_configurations.some((mc) => mc.id === routingTargetId)
    );

  async function handleRoutingEnabledChange(checked: boolean) {
    if (pendingRoutingEnabled !== null) return;
    setPendingRoutingEnabled(checked);
    try {
      await updateModelRouting({ model_routing_enabled: checked });
      await mutate(SWR_KEYS.settings);
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("toasts.settingsUpdateFailed")
      );
    } finally {
      setPendingRoutingEnabled(null);
    }
  }

  async function handleRoutingTargetChange(
    modelConfigurationId: number | null
  ) {
    if (pendingRoutingTarget !== null) return;
    setPendingRoutingTarget({ id: modelConfigurationId });
    try {
      await updateModelRouting({
        model_routing_model_configuration_id: modelConfigurationId,
      });
      // The backend may have flipped the router's visibility.
      await Promise.all([
        mutate(SWR_KEYS.settings),
        refreshLlmProviderCaches(mutate),
      ]);
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("toasts.settingsUpdateFailed")
      );
    } finally {
      setPendingRoutingTarget(null);
    }
  }

  return (
    <SettingsLayouts.Root loading={!existingLlmProviders}>
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("pages.defaultModels.description", {
          appName: settings.appName,
        })}
        divider
      />

      <SettingsLayouts.Body>
        <>
          {/* Each section always shows; one with nothing to choose from is
                disabled, and its tooltip says what to set up. */}
          {/* ── Chat: the chat defaults, then the task models ── */}
          <Section
            gap={3}
            height="fit"
            alignItems="stretch"
            justifyContent="start"
          >
            <Content
              font="main-content-emphasis"
              title={t("sections.chat.title")}
            />
            <Disabled
              disabled={!hasProviders}
              tooltip={t("sections.chat.empty")}
              tooltipAlign="follow"
            >
              <Card border="solid" rounding={4}>
                <Section alignItems="stretch">
                  <InputHorizontal
                    title={t("defaultModel.title")}
                    description={t("defaultModel.description")}
                    center
                    withLabel
                    fillInput
                  >
                    <SimpleModelSelector
                      providers={filterModelConfigurations(
                        existingLlmProviders ?? [],
                        { keep: defaultModelConfigId }
                      )}
                      value={defaultModelConfigId}
                      grouped={
                        !(
                          pendingHideGrouping ?? settings.hide_provider_grouping
                        )
                      }
                      modelPaging={modelPaging}
                      onChange={(modelConfigurationId) => {
                        const opt = findLlmOptionById(
                          existingLlmProviders,
                          modelConfigurationId
                        );
                        // Keyed on the model configuration id. Matching on provider
                        // type plus display name picks the first of several
                        // same-named providers — and nameless providers are the
                        // common case, so `!p.name && !opt.name` matched any of
                        // them. The backend accepts the wrong provider whenever it
                        // also hosts a model of that name, so this failed silently.
                        const provider = findProviderOwningModelConfig(
                          existingLlmProviders,
                          modelConfigurationId
                        );
                        if (provider && opt) {
                          return handleDefaultModelChange(
                            `${provider.id}:${opt.modelName}`
                          );
                        }
                      }}
                    />
                  </InputHorizontal>
                  <ChatNamingModelSetting />
                  <SearchSelectionModelSetting />
                  <InputHorizontal
                    title={t("modelRouting.autoMode.title")}
                    description={t("modelRouting.autoMode.description")}
                    // On with no router model at all: the Router Model row is
                    // hidden, so the error sits here.
                    error={
                      routingEnabled && noRouterModels
                        ? t("modelRouting.autoMode.noRoutersError")
                        : undefined
                    }
                    withLabel
                    disabled={autoModeLocked}
                    // Only once the list is known to be empty; while it loads the
                    // switch is locked without a reason to give.
                    disabledTooltip={
                      noRouterModels
                        ? t("modelRouting.autoMode.noRoutersTooltip")
                        : undefined
                    }
                  >
                    <InputSwitch
                      checked={routingEnabled}
                      disabled={pendingRoutingEnabled !== null}
                      onCheckedChange={(checked) => {
                        void handleRoutingEnabledChange(checked);
                      }}
                    />
                  </InputHorizontal>
                  {routingEnabled && !noRouterModels && (
                    <InputHorizontal
                      title={t("modelRouting.target.title")}
                      description={t("modelRouting.target.description")}
                      error={
                        routingTargetMissing
                          ? t("modelRouting.target.missing")
                          : undefined
                      }
                      withLabel
                      disabled={!!routerProvidersError}
                      // The loader spans the input column; the select hugs.
                      fillInput={routerProvidersLoading}
                    >
                      {routerProvidersLoading ? (
                        <DropdownLoader />
                      ) : (
                        <SimpleModelSelector
                          // Clearable: re-picking the chosen router unsets it.
                          nullable
                          providers={routerProviders ?? []}
                          isError={
                            routerProvidersError || routingTargetMissing
                              ? true
                              : undefined
                          }
                          value={routingTargetId}
                          disabled={
                            pendingRoutingTarget !== null ||
                            !!routerProvidersError
                          }
                          grouped={
                            !(
                              pendingHideGrouping ??
                              settings.hide_provider_grouping
                            )
                          }
                          onChange={(modelConfigurationId) => {
                            void handleRoutingTargetChange(
                              modelConfigurationId
                            );
                          }}
                        />
                      )}
                    </InputHorizontal>
                  )}
                  <Divider paddingParallel={0} paddingPerpendicular={0} />
                  <InputHorizontal
                    title={t("reasoning.title")}
                    description={t("reasoning.description")}
                    withLabel
                  >
                    <InputSwitch
                      id="reasoning_override_enabled"
                      checked={
                        pendingChatControls.reasoning_override_enabled ??
                        settings.reasoning_override_enabled ??
                        true
                      }
                      disabled={
                        pendingChatControls.reasoning_override_enabled !==
                        undefined
                      }
                      onCheckedChange={(checked) => {
                        void handleChatControlChange(
                          "reasoning_override_enabled",
                          checked
                        );
                      }}
                    />
                  </InputHorizontal>
                  <InputHorizontal
                    title={t("temperature.title")}
                    description={t("temperature.description")}
                    withLabel
                  >
                    <InputSwitch
                      checked={
                        pendingChatControls.temperature_override_enabled ??
                        settings.temperature_override_enabled ??
                        true
                      }
                      disabled={
                        pendingChatControls.temperature_override_enabled !==
                        undefined
                      }
                      onCheckedChange={(checked) => {
                        void handleChatControlChange(
                          "temperature_override_enabled",
                          checked
                        );
                      }}
                    />
                  </InputHorizontal>
                  {hasProviderGrouping && (
                    <InputHorizontal
                      title={t("hideProviderGrouping.title")}
                      description={t("hideProviderGrouping.description")}
                      withLabel
                    >
                      <InputSwitch
                        checked={
                          pendingHideGrouping ??
                          settings.hide_provider_grouping ??
                          false
                        }
                        disabled={pendingHideGrouping !== null}
                        onCheckedChange={(checked) => {
                          void handleHideProviderGroupingChange(checked);
                        }}
                      />
                    </InputHorizontal>
                  )}
                </Section>
              </Card>
            </Disabled>
          </Section>

          {/* ── Image Generation: the default image model ── */}
          <Section
            gap={3}
            height="fit"
            alignItems="stretch"
            justifyContent="start"
          >
            <Content
              font="main-content-emphasis"
              title={t("sections.imageGeneration.title")}
            />
            <Disabled
              disabled={!hasImageModels}
              tooltip={t("sections.imageGeneration.empty")}
              tooltipAlign="follow"
            >
              <Card border="solid" rounding={4}>
                <DefaultImageModelSetting />
              </Card>
            </Disabled>
          </Section>

          {/* ── Voice: the default speech-to-text and text-to-speech models ── */}
          <Section
            gap={3}
            height="fit"
            alignItems="stretch"
            justifyContent="start"
          >
            <Content
              font="main-content-emphasis"
              title={t("sections.voice.title")}
            />
            <Disabled
              disabled={!isAdmin || !hasVoiceModels}
              tooltip={
                !isAdmin
                  ? tVoice("adminOnlyTooltip")
                  : t("sections.voice.empty")
              }
              tooltipAlign="follow"
            >
              <Card border="solid" rounding={4}>
                <Section alignItems="stretch">
                  <DefaultVoiceModelSetting mode="stt" enabled={isAdmin} />
                  <DefaultVoiceModelSetting mode="tts" enabled={isAdmin} />
                </Section>
              </Card>
            </Disabled>
          </Section>

          <Divider paddingParallel={0} paddingPerpendicular={0} />
        </>

        {/* ── Cost Overrides — negotiated per-model rates for usage costing ── */}
        <CostOverridesPanel />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
