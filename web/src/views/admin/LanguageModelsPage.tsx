"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useLabelBadge } from "@/lib/badges/components";
import { useState, useMemo, useEffect } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
  useAdminLanguageModel,
  useAdminLanguageModels,
  useAdminLanguageModelsWithImageModels,
} from "@/lib/languageModels/hooks";
import { useProviderNames } from "@/lib/languageModels/useProviderNames";
import { DropdownLoader } from "@opal/loaders";
import {
  CardGrid,
  Content,
  ContentAction,
  InputHorizontal,
  toast,
  useErrorToast,
  Section,
} from "@opal/layouts";
import {
  Button,
  Divider,
  MessageCard,
  SelectCard,
  InputSwitch,
  Text,
  Card,
} from "@opal/components";
import { Hoverable, Disabled } from "@opal/core";
import { SvgArrowExchange, SvgSettings, SvgTrash } from "@opal/icons";
import { SettingsLayouts } from "@opal/layouts";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { getProvider } from "@/lib/languageModels/utils";
import {
  refreshLlmProviderCaches,
  setDefaultLlmModelAndRefresh,
} from "@/lib/languageModels/cache";
import {
  deleteLlmProvider,
  updateDefaults,
  updateModelRouting,
} from "@/lib/languageModels/svc";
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
import { ConfirmationModalLayout } from "@opal/layouts";
import { useCreateModal } from "@opal/components";
import { LLMProviderName, LLMProviderView } from "@/lib/languageModels/types";
import { markdown } from "@opal/utils";
import { usePHFeatureFlag, PHFeatureFlag } from "@/lib/analytics/hooks";
import CostOverridesPanel from "@/views/admin/CostOverridesPanel";
import DecisionModelSetting from "@/views/admin/DecisionModelSetting";
import {
  ChatNamingModelSetting,
  SearchDecisionModelSetting,
} from "@/views/admin/ChatTaskModelSettings";
import { DefaultImageModelSetting } from "@/lib/imageGeneration/components";
import {
  DefaultChoiceRows,
  buildDefaultChanges,
  choicesComplete,
  useCurrentDefaults,
  useDefaultCandidates,
  type DefaultChoices,
} from "@/sections/modals/languageModels/defaults";
import { useImageGenerationConfigs } from "@/lib/imageGeneration/hooks";

// Settings toggles that gate per-chat model controls in the model picker.
type ChatControlKey =
  | "reasoning_override_enabled"
  | "temperature_override_enabled";

const route = ADMIN_ROUTES.LLM_MODELS;

// ============================================================================
// Provider grouping (keyed by provider name from the API)
// ============================================================================

// The "Add Provider" area is split into labeled groups. Provider names must
// match the backend's WELL_KNOWN_PROVIDER_NAMES (minus any that lack a
// dedicated modal); order within each group controls display order.
interface ProviderGroup {
  // Stable React key, independent of the translated title.
  id: string;
  title: string;
  description?: string;
  // Emphasized (main-content) header vs. a lighter secondary sub-header.
  emphasis?: boolean;
  providerNames: string[];
  // Append the custom-provider card to this group.
  includeCustom?: boolean;
}

// ============================================================================
// ExistingProviderCard — card for configured (existing) providers
// ============================================================================

interface ExistingProviderCardProps {
  provider: LLMProviderView;
  isDefaultText: boolean;
  isDefaultImage: boolean;
  isLastProvider: boolean;
}

function ExistingProviderCard({
  provider,
  isDefaultText,
  isDefaultImage,
  isLastProvider,
}: ExistingProviderCardProps) {
  const t = useTranslations("admin.languageModels");
  const defaultChatBadge = useLabelBadge("defaultChat");
  const defaultImageBadge = useLabelBadge("defaultImage");
  const badges = [
    ...(isDefaultText ? [defaultChatBadge] : []),
    ...(isDefaultImage ? [defaultImageBadge] : []),
  ];
  const { mutate } = useSWRConfig();
  const providerModal = useCreateModal();
  const setIsOpen = providerModal.toggle;
  const deleteModal = useCreateModal();
  // The listing holds one page of models and the edit modal needs them all,
  // so a provider with more is loaded whole before the modal opens.
  const isPaged = provider.next_model_configuration_offset != null;
  const { llmProvider: fetchedProvider, error: fullProviderError } =
    useAdminLanguageModel(
      providerModal.isPresent && isPaged ? provider.id : null
    );
  const fullProvider = isPaged ? fetchedProvider : provider;
  useEffect(() => {
    if (!fullProviderError) return;
    toast.error(
      t("toasts.providerLoadFailed", {
        message:
          fullProviderError instanceof Error
            ? fullProviderError.message
            : t("toasts.unknownError"),
      })
    );
    setIsOpen(false);
    // Drop the cached failure so the next open fetches again instead of
    // replaying it.
    void mutate(SWR_KEYS.adminLlmProvider(provider.id), undefined, {
      revalidate: false,
    });
  }, [fullProviderError, provider.id, mutate, t]);

  // Defaults this provider holds: each moves to a chosen model, or, when no
  // other model can take it over, is cleared with the provider.
  const affectedDefaults = useCurrentDefaults().filter(
    (current) => current.providerId === provider.id
  );
  const { candidates: defaultCandidates, ready: candidatesReady } =
    useDefaultCandidates({ exclude: provider.id });
  const [defaultChoices, setDefaultChoices] = useState<DefaultChoices>({});
  const canDelete =
    affectedDefaults.length === 0 ||
    (candidatesReady &&
      choicesComplete(affectedDefaults, defaultCandidates, defaultChoices));

  function openDeleteModal() {
    // Choices from an earlier visit may name models that are gone.
    setDefaultChoices({});
    deleteModal.toggle(true);
  }

  const handleDelete = async () => {
    try {
      const defaultChanges = buildDefaultChanges(
        affectedDefaults,
        defaultCandidates,
        defaultChoices
      );
      if (Object.keys(defaultChanges).length > 0) {
        await updateDefaults(defaultChanges);
      }
      // The defaults are moved or cleared, so nothing holds the delete.
      await deleteLlmProvider(provider.id, true);
      await refreshLlmProviderCaches(mutate);
      deleteModal.toggle(false);
    } catch (e) {
      // The defaults may have moved before the delete failed.
      void refreshLlmProviderCaches(mutate);
      const message = e instanceof Error ? e.message : t("toasts.unknownError");
      toast.error(t("toasts.providerDeleteFailed", { message }));
    }
  };

  const providerEntry = getProvider(provider.provider, provider);
  const { icon, Modal } = providerEntry;
  const providerNames = useProviderNames()(providerEntry);
  const { companyName } = providerNames;
  const displayName = provider.name || providerNames.productName;

  return (
    <>
      <providerModal.Provider>
        {fullProvider && (
          <Modal existingLlmProvider={fullProvider} onOpenChange={setIsOpen} />
        )}
      </providerModal.Provider>

      <deleteModal.Provider>
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={markdown(t("deleteModal.title", { provider: displayName }))}
          onClose={() => deleteModal.toggle(false)}
          submit={
            <Button
              variant="danger"
              onClick={handleDelete}
              disabled={!canDelete}
            >
              {t("deleteModal.submit.label")}
            </Button>
          }
        >
          <Section alignItems="start" gap={2}>
            <Text font="main-ui-body" color="text-03">
              {markdown(
                t("deleteModal.description", {
                  provider: displayName,
                })
              )}
            </Text>
            {isLastProvider && (
              <Text font="main-ui-body" color="text-03">
                {t("deleteModal.lastProviderNote")}
              </Text>
            )}
            {affectedDefaults.length > 0 && (
              <>
                <Text font="main-ui-body" color="text-03">
                  {t("defaultChanges.deleteDescription")}
                </Text>
                <DefaultChoiceRows
                  affected={affectedDefaults}
                  candidates={defaultCandidates}
                  choices={defaultChoices}
                  onChange={(role, choice) =>
                    setDefaultChoices((prev) => ({ ...prev, [role]: choice }))
                  }
                />
              </>
            )}
          </Section>
        </ConfirmationModalLayout>
      </deleteModal.Provider>

      <Hoverable.Root
        group="ExistingProviderCard"
        interaction={deleteModal.isOpen ? "hover" : "rest"}
      >
        <SelectCard
          state="filled"
          padding={2}
          rounding={4}
          // A name to select the card by. The Edit and Delete buttons inside
          // are labelled "Edit <name>" / "Delete <name>", so an exact match on
          // the bare name reaches the card alone.
          aria-label={displayName}
          onClick={() => setIsOpen(true)}
        >
          <ContentAction
            font="main-ui-action"
            icon={icon}
            title={displayName}
            description={companyName}
            titleMaxLines={1}
            descriptionMaxLines={1}
            padding={2}
            badge={badges.length > 0 ? badges : undefined}
            rightChildren={
              <div className="flex flex-row">
                <Hoverable.Item
                  group="ExistingProviderCard"
                  variant="appear-on-hover"
                >
                  <Button
                    icon={SvgTrash}
                    prominence="tertiary"
                    aria-label={t("providerCard.deleteButton.ariaLabel", {
                      provider: displayName,
                    })}
                    onClick={(e) => {
                      e.stopPropagation();
                      openDeleteModal();
                    }}
                  />
                </Hoverable.Item>
                <Button
                  icon={SvgSettings}
                  prominence="tertiary"
                  aria-label={t("providerCard.editButton.ariaLabel", {
                    provider: displayName,
                  })}
                  onClick={(e) => {
                    e.stopPropagation();
                    setIsOpen(true);
                  }}
                />
              </div>
            }
          />
        </SelectCard>
      </Hoverable.Root>
    </>
  );
}

// ============================================================================
// NewProviderCard — card for the "Add Provider" list
// ============================================================================

interface NewProviderCardProps {
  providerName: string;
  isFirstProvider: boolean;
}

function NewProviderCard({
  providerName,
  isFirstProvider,
}: NewProviderCardProps) {
  const t = useTranslations("admin.languageModels");
  const providerModal = useCreateModal();
  const setIsOpen = providerModal.toggle;
  const providerEntry = getProvider(providerName);
  const { icon, Modal } = providerEntry;
  const { productName, companyName } = useProviderNames()(providerEntry);

  return (
    <SelectCard
      state="empty"
      padding={2}
      rounding={4}
      // A name to select the card by. It carries the company as well as the
      // product, because the card reads "GPT" with "OpenAI" underneath and
      // callers look for the company.
      aria-label={t("newProviderCard.ariaLabel", {
        company: companyName,
        product: productName,
      })}
      onClick={() => setIsOpen(true)}
    >
      <ContentAction
        font="main-ui-action"
        icon={icon}
        title={productName}
        description={companyName}
        titleMaxLines={1}
        descriptionMaxLines={1}
        padding={2}
        rightChildren={
          <Button
            rightIcon={SvgArrowExchange}
            prominence="tertiary"
            onClick={(e) => {
              e.stopPropagation();
              setIsOpen(true);
            }}
          >
            {/* A provider without a brand (OpenAI-compatible) is set up,
                like the custom card, rather than connected. */}
            {providerEntry.copyKey
              ? t("newCustomProviderCard.setUpButton.label")
              : t("newProviderCard.connectButton.label")}
          </Button>
        }
      />
      <providerModal.Provider>
        <Modal shouldMarkAsDefault={isFirstProvider} onOpenChange={setIsOpen} />
      </providerModal.Provider>
    </SelectCard>
  );
}

// ============================================================================
// NewCustomProviderCard — card for adding a custom LLM provider
// ============================================================================

interface NewCustomProviderCardProps {
  isFirstProvider: boolean;
}

function NewCustomProviderCard({
  isFirstProvider,
}: NewCustomProviderCardProps) {
  const t = useTranslations("admin.languageModels");
  const providerModal = useCreateModal();
  const setIsOpen = providerModal.toggle;
  const providerEntry = getProvider("custom");
  const { icon, Modal } = providerEntry;
  const { productName, companyName } = useProviderNames()(providerEntry);

  return (
    <>
      <providerModal.Provider>
        <Modal shouldMarkAsDefault={isFirstProvider} onOpenChange={setIsOpen} />
      </providerModal.Provider>

      <SelectCard
        state="empty"
        padding={2}
        rounding={4}
        onClick={() => setIsOpen(true)}
      >
        <ContentAction
          font="main-ui-action"
          icon={icon}
          title={productName}
          description={companyName}
          titleMaxLines={1}
          descriptionMaxLines={1}
          padding={2}
          rightChildren={
            <Button
              rightIcon={SvgArrowExchange}
              prominence="tertiary"
              onClick={(e) => {
                e.stopPropagation();
                setIsOpen(true);
              }}
            >
              {t("newCustomProviderCard.setUpButton.label")}
            </Button>
          }
        />
      </SelectCard>
    </>
  );
}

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
  const { configs: imageConfigs, defaultConfig: defaultImageConfig } =
    useImageGenerationConfigs();
  const { llmProviders: imageModelProviders } =
    useAdminLanguageModelsWithImageModels();
  // While loading, the sections stay enabled rather than flash disabled.
  const hasImageModels = imageConfigs?.length !== 0;
  const isConfigurationDisabled = usePHFeatureFlag(
    PHFeatureFlag.LANGUAGE_MODEL_CONFIGURATION_DISABLED
  );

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

  const providerGroups = useMemo<ProviderGroup[]>(
    () => [
      {
        id: "addProvider",
        title: t("groups.addProvider.title"),
        description: t("groups.addProvider.description", {
          appName: settings.appName,
        }),
        emphasis: true,
        providerNames: [
          LLMProviderName.OPENAI,
          LLMProviderName.ANTHROPIC,
          LLMProviderName.VERTEX_AI,
          LLMProviderName.BEDROCK,
          LLMProviderName.AZURE,
        ],
      },
      {
        id: "gateways",
        title: t("groups.gateways.title"),
        providerNames: [
          LLMProviderName.OPENROUTER,
          LLMProviderName.LITELLM_PROXY,
          LLMProviderName.PORTKEY,
          LLMProviderName.VERCEL_AI_GATEWAY,
          LLMProviderName.TRUEFOUNDRY,
          LLMProviderName.NEBIUS_TOKENFACTORY,
          LLMProviderName.BIFROST,
        ],
      },
      {
        id: "selfHosted",
        title: t("groups.selfHosted.title"),
        providerNames: [
          LLMProviderName.OLLAMA_CHAT,
          LLMProviderName.LM_STUDIO,
          LLMProviderName.OPENAI_COMPATIBLE,
        ],
        includeCustom: true,
      },
      {
        id: "decisions",
        title: t("groups.decisions.title"),
        providerNames: [LLMProviderName.TYPESAFE, LLMProviderName.ZOOM_AI],
      },
    ],
    [t, settings.appName]
  );

  const chatProviders = (existingLlmProviders ?? []).filter(
    (provider) => !getProvider(provider.provider).decisionOnly
  );
  const hasProviders = chatProviders.length > 0;
  const hasDecisionProviders = (existingLlmProviders ?? []).some(
    (provider) => getProvider(provider.provider).decisionOnly
  );
  const chatProviderCount = chatProviders.length;
  const isFirstProvider = chatProviderCount === 0;

  // Providers made for an image model with its own key (legacy) are not in
  // the paged listing. They get a card too, with their image models left out
  // of the chat model list, as the other cards have.
  const imageOnlyProviders = (imageModelProviders ?? [])
    .filter(
      (provider) =>
        !(existingLlmProviders ?? []).some((p) => p.id === provider.id)
    )
    .map((provider) => ({
      ...provider,
      model_configurations: provider.model_configurations.filter(
        (m) => m.supports_image_generation !== true || m.supports_chat === true
      ),
    }));

  // Every connected provider, decision-only ones too, the default first.
  const sortedProviders = [
    ...(existingLlmProviders ?? []),
    ...imageOnlyProviders,
  ].sort((a, b) => {
    const aIsDefault = defaultText?.provider_id === a.id;
    const bIsDefault = defaultText?.provider_id === b.id;
    if (aIsDefault && !bIsDefault) return -1;
    if (!aIsDefault && bIsDefault) return 1;
    return 0;
  });

  // Pre-filter to providers that have at least one visible model
  const providersWithVisibleModels = chatProviders
    .map((provider) => ({
      provider,
      visibleModels: provider.model_configurations.filter((m) => m.is_visible),
    }))
    .filter(({ visibleModels }) => visibleModels.length > 0);

  // Default model logic — use the global default from the API response
  const currentDefaultValue = defaultText
    ? `${defaultText.provider_id}:${defaultText.model_name}`
    : undefined;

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
              tooltip={t("noProviders.title")}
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

          {/* ── Decisions: the decision model ── */}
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
            {/* Search Decision also runs on chat models, so the card needs
                  either kind of provider. */}
            <Disabled
              disabled={!hasProviders && !hasDecisionProviders}
              tooltip={t("sections.decisions.empty")}
              tooltipAlign="follow"
            >
              <Card border="solid" rounding={4}>
                <Section alignItems="stretch">
                  <DecisionModelSetting />
                  <SearchDecisionModelSetting />
                </Section>
              </Card>
            </Disabled>
          </Section>

          <Divider paddingParallel={0} paddingPerpendicular={0} />
        </>

        {/* ── Available Providers (only when providers exist) ── */}
        {sortedProviders.length > 0 && (
          <>
            <Section
              gap={3}
              height="fit"
              alignItems="stretch"
              justifyContent="start"
            >
              <Content
                font="main-content-emphasis"
                title={t("availableProviders.title")}
              />

              <div className="flex flex-col gap-2">
                {sortedProviders.map((provider) => (
                  <ExistingProviderCard
                    key={provider.id}
                    provider={provider}
                    isDefaultText={defaultText?.provider_id === provider.id}
                    isDefaultImage={
                      defaultImageConfig?.llm_provider_id === provider.id
                    }
                    isLastProvider={
                      chatProviderCount === 1 &&
                      !getProvider(provider.provider).decisionOnly
                    }
                  />
                ))}
              </div>
            </Section>
          </>
        )}

        {/* ── LLM configuration disablement notice ── */}
        {isConfigurationDisabled && (
          <MessageCard
            title={t("configurationDisabled.title")}
            description={t("configurationDisabled.description")}
          />
        )}

        {/* ── Add Provider groups (always visible) ── */}
        <Disabled disabled={isConfigurationDisabled}>
          <div className="flex flex-col gap-8">
            {providerGroups.map((group) => (
              <Section
                key={group.id}
                gap={3}
                height="fit"
                alignItems="stretch"
                justifyContent="start"
              >
                {group.emphasis ? (
                  <Content
                    font="main-content-emphasis"
                    title={group.title}
                    description={group.description}
                  />
                ) : (
                  <Text font="main-ui-action" color="text-03">
                    {group.title}
                  </Text>
                )}

                <CardGrid>
                  {group.providerNames.map((name) => (
                    <NewProviderCard
                      key={name}
                      providerName={name}
                      isFirstProvider={isFirstProvider}
                    />
                  ))}
                  {group.includeCustom && (
                    <NewCustomProviderCard isFirstProvider={isFirstProvider} />
                  )}
                </CardGrid>
              </Section>
            ))}
          </div>
        </Disabled>

        <Divider paddingParallel={0} paddingPerpendicular={0} />

        {/* ── Cost Overrides — negotiated per-model rates for usage costing ── */}
        <CostOverridesPanel />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
