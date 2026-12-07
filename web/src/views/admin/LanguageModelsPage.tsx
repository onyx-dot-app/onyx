"use client";

import { SvgSlash } from "@opal/icons";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useState, useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
  useAdminLanguageModels,
  useAdminLanguageModelsWithImageModels,
} from "@/lib/languageModels/hooks";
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
import { markdown } from "@opal/utils";
import {
  refreshLlmProviderCaches,
  setDefaultLlmModelAndRefresh,
} from "@/lib/languageModels/cache";
import { updateModelRouting } from "@/lib/languageModels/svc";
import { buildLlmOptions, groupLlmOptions } from "@/lib/languageModels/options";
import {
  findProviderOwningModelConfig,
  providerPurpose,
} from "@/lib/languageModels/utils";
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
import { DefaultVoiceModelSetting } from "@/lib/voice/components";
import {
  ChatNamingModelSetting,
  MemoryDreamingModelSetting,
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
  const tModelSelector = useTranslations("chat.modelSelector");
  const adminRouteTitle = useAdminRouteTitle();
  const { mutate } = useSWRConfig();
  const settings = useSettings();
  // Optimistic value while the save is in flight. It also locks the switch so
  // a second click cannot resubmit the stale stored value.
  const [pendingHideGrouping, setPendingHideGrouping] = useState<
    boolean | null
  >(null);
  const [pendingChatControls, setPendingChatControls] = useState<
    Partial<Record<ChatControlKey, boolean>>
  >({});
  const {
    llmProviders: existingLlmProviders,
    defaultText,
    modelPaging,
  } = useAdminLanguageModels();
  const { configs: imageConfigs } = useImageGenerationConfigs();
  // Voice models can sit past the paged listing's page, so the voice
  // section reads the full listing. While loading, it stays enabled rather
  // than flash disabled.
  const { llmProviders: allLlmProviders } =
    useAdminLanguageModelsWithImageModels();
  const hasVoiceModels =
    allLlmProviders === undefined ||
    allLlmProviders.some((provider) =>
      provider.model_configurations.some(
        (model) =>
          model.is_visible && (model.supports_stt || model.supports_tts)
      )
    );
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
    // The router can be the chat default (Auto Model) while hidden from the
    // paged listing, so each list is searched for the model on its own: a
    // provider in both lists may page out the router in the first.
    for (const providers of [existingLlmProviders, routerProviders ?? []]) {
      const id = providers
        .find((p) => p.id === defaultText.provider_id)
        ?.model_configurations.find(
          (m) => m.name === defaultText.model_name
        )?.id;
      if (id !== undefined) return id;
    }
    return null;
  }, [defaultText, existingLlmProviders, routerProviders]);

  const chatProviders = (existingLlmProviders ?? []).filter(
    (provider) => providerPurpose(provider) === "chat"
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

  const routingEnabled = settings.model_routing_enabled ?? false;
  // Auto Mode needs a router. Turning it off stays possible, so a router
  // removed after the fact cannot lock it on.
  const noRouterModels = routerProviders?.length === 0;
  // Turning Auto Mode on waits for a router list that has one. Turning it
  // off stays possible, so a router removed after the fact cannot lock it on.
  const routersUnknown =
    routerProviders === undefined || !!routerProvidersError;
  const autoModeLocked = (routersUnknown || noRouterModels) && !routingEnabled;
  const routingTargetId: number | null =
    settings.model_routing_model_configuration_id ?? null;
  // On without a router that exists (none chosen, cleared, or deleted since):
  // the chat picker offers no Auto option, so the admin is told.
  const routingTargetMissing =
    routingEnabled &&
    routerProviders !== undefined &&
    !routerProviders.some((provider) =>
      provider.model_configurations.some((mc) => mc.id === routingTargetId)
    );

  // One call sets both: a router turns Auto Mode on with it, null turns it
  // off and keeps the stored router.
  async function handleRoutingChange(modelConfigurationId: number | null) {
    try {
      await updateModelRouting(
        modelConfigurationId === null
          ? { model_routing_enabled: false }
          : {
              model_routing_enabled: true,
              model_routing_model_configuration_id: modelConfigurationId,
            }
      );
      // The backend may have flipped the router's visibility.
      await Promise.all([
        mutate(SWR_KEYS.settings),
        refreshLlmProviderCaches(mutate),
      ]);
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("toasts.settingsUpdateFailed")
      );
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
              tooltip={markdown(
                t("sections.chat.empty", {
                  url: ADMIN_ROUTES.AI_PROVIDERS.path,
                })
              )}
              // Above the card: it spans the page, so the side has no room.
              tooltipSide="top"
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
                      disabled={!hasProviders}
                      // Only once the router list confirms the target: a
                      // pick needs the router's provider to save.
                      autoOption={
                        routingEnabled &&
                        routingTargetId !== null &&
                        routerProviders !== undefined &&
                        !routingTargetMissing
                          ? {
                              modelConfigurationId: routingTargetId,
                              label: tModelSelector("autoItem.label"),
                              description: tModelSelector(
                                "autoItem.description"
                              ),
                            }
                          : undefined
                      }
                      onChange={(modelConfigurationId) => {
                        // Auto Model: the router becomes the chat default.
                        const router =
                          modelConfigurationId === routingTargetId
                            ? routerProviders?.find((p) =>
                                p.model_configurations.some(
                                  (mc) => mc.id === modelConfigurationId
                                )
                              )
                            : undefined;
                        const routerModel = router?.model_configurations.find(
                          (mc) => mc.id === modelConfigurationId
                        );
                        if (router && routerModel) {
                          return handleDefaultModelChange(
                            `${router.id}:${routerModel.name}`
                          );
                        }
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
                  <ChatNamingModelSetting disabled={!hasProviders} />
                  <MemoryDreamingModelSetting disabled={!hasProviders} />
                  {/* Router Model: picking a router turns Auto Mode on; the
                      null row turns it off. */}
                  <InputHorizontal
                    title={t("modelRouting.target.title")}
                    description={t("modelRouting.target.description")}
                    error={
                      routingEnabled && noRouterModels
                        ? t("modelRouting.autoMode.noRoutersError")
                        : routingTargetMissing
                          ? t("modelRouting.target.missing")
                          : undefined
                    }
                    withLabel
                    disabled={autoModeLocked}
                    // Only once the list is known to be empty; while it loads
                    // the row is locked without a reason to give.
                    disabledTooltip={
                      noRouterModels
                        ? markdown(
                            t("modelRouting.autoMode.noRoutersTooltip", {
                              url: ADMIN_ROUTES.AI_PROVIDERS.path,
                            })
                          )
                        : undefined
                    }
                    fillInput
                  >
                    {/* While Auto Mode is on, the select stays so that
                        "Disable Auto Mode" is always there. */}
                    {routerProvidersLoading && !routingEnabled ? (
                      <DropdownLoader />
                    ) : (
                      <SimpleModelSelector
                        nullable
                        globalDefault={{
                          icon: SvgSlash,
                          label: t("modelRouting.autoMode.disable.label"),
                        }}
                        providers={routerProviders ?? []}
                        isError={
                          routerProvidersError || routingTargetMissing
                            ? true
                            : undefined
                        }
                        value={routingEnabled ? routingTargetId : null}
                        // On without a router, "Disable Auto Mode" still
                        // turns it off.
                        emitNullWhenEmpty={routingEnabled}
                        // A router list error still leaves "Disable Auto Mode";
                        // without the list there is nothing else to pick.
                        disabled={autoModeLocked}
                        grouped={
                          !(
                            pendingHideGrouping ??
                            settings.hide_provider_grouping
                          )
                        }
                        onChange={(modelConfigurationId) =>
                          handleRoutingChange(modelConfigurationId)
                        }
                      />
                    )}
                  </InputHorizontal>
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
              tooltip={markdown(
                t("sections.imageGeneration.empty", {
                  url: ADMIN_ROUTES.AI_PROVIDERS.path,
                })
              )}
              // Above the card: it spans the page, so the side has no room.
              tooltipSide="top"
              tooltipAlign="follow"
            >
              <Card border="solid" rounding={4}>
                <DefaultImageModelSetting />
              </Card>
            </Disabled>
          </Section>

          {/* ── Decisions: the models that decide for a feature ── */}
          <Section
            gap={3}
            height="fit"
            alignItems="stretch"
            justifyContent="start"
          >
            <Content
              font="main-content-emphasis"
              title={t("sections.decisions.title")}
            />
            {/* Its select offers the chat models, so it waits on them too. */}
            <Disabled
              disabled={!hasProviders}
              tooltip={markdown(
                t("sections.chat.empty", {
                  url: ADMIN_ROUTES.AI_PROVIDERS.path,
                })
              )}
              // Above the card: it spans the page, so the side has no room.
              tooltipSide="top"
              tooltipAlign="follow"
            >
              <Card border="solid" rounding={4}>
                <SearchSelectionModelSetting disabled={!hasProviders} />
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
              disabled={!hasVoiceModels}
              tooltip={markdown(
                t("sections.voice.empty", {
                  url: ADMIN_ROUTES.AI_PROVIDERS.path,
                })
              )}
              // Above the card: it spans the page, so the side has no room.
              tooltipSide="top"
              tooltipAlign="follow"
            >
              <Card border="solid" rounding={4}>
                <Section alignItems="stretch">
                  <DefaultVoiceModelSetting direction="stt" />
                  <DefaultVoiceModelSetting direction="tts" />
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
