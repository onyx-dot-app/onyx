"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useLabelBadge } from "@/lib/badges/components";
import { useState, useMemo, useEffect, useDeferredValue } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  useAdminLanguageModel,
  useAdminLanguageModels,
  useAdminLanguageModelsWithImageModels,
} from "@/lib/languageModels/hooks";
import { useProviderNames } from "@/lib/languageModels/useProviderNames";
import {
  CardGrid,
  Content,
  ContentAction,
  ContentIndent,
  toast,
  Section,
} from "@opal/layouts";
import { Badge, Button, MessageCard, SelectCard, Text } from "@opal/components";
import { Hoverable, Disabled } from "@opal/core";
import { SvgArrowExchange, SvgSettings, SvgTrash } from "@opal/icons";
import { SettingsLayouts } from "@opal/layouts";
import { useSearchableGrid } from "@opal/hooks";
import { GridSearchInput, NoResults } from "@/lib/common/components";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { getProvider } from "@/lib/languageModels/utils";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { deleteLlmProvider, updateDefaults } from "@/lib/languageModels/svc";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ConfirmationModalLayout } from "@opal/layouts";
import { useCreateModal } from "@opal/components";
import { LLMProviderName, LLMProviderView } from "@/lib/languageModels/types";
import { markdown } from "@opal/utils";
import { usePHFeatureFlag, PHFeatureFlag } from "@/lib/analytics/hooks";
import {
  DefaultChoiceRows,
  buildDefaultChanges,
  choicesComplete,
  useCurrentDefaults,
  useDefaultCandidates,
  type DefaultChoices,
} from "@/sections/modals/languageModels/defaults";
import { useImageGenerationConfigs } from "@/lib/imageGeneration/hooks";
import { useUser } from "@/providers/UserProvider";
import { useVoiceProviders } from "@/lib/voice/hooks";
import {
  VoiceDisconnectModal,
  VoiceProviderSetupModal,
} from "@/lib/voice/components";
import {
  VOICE_PROVIDER_TYPES,
  getVoiceProviderDetail,
  voiceProviderSupports,
} from "@/lib/voice/utils";
import type { VoiceProviderView } from "@/lib/voice/types";

const route = ADMIN_ROUTES.AI_PROVIDERS;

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
          // Lets the search field find the first card to focus.
          data-provider-card=""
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
              <Section flexDirection="row" width="fit" height="fit" gap={0}>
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
              </Section>
            }
          />
        </SelectCard>
      </Hoverable.Root>
    </>
  );
}

// ============================================================================
// Voice providers — kept in their own table, one per provider type
// ============================================================================

interface VoiceCapabilityBadgesProps {
  providerType: string;
}

/** A badge for each direction the provider serves, under the card's title. */
function VoiceCapabilityBadges({ providerType }: VoiceCapabilityBadgesProps) {
  const t = useTranslations("admin.voice");
  return (
    // Lines up under the title: the ContentAction padding (0.5rem), then the
    // content's icon box and gap.
    <div className="ps-2 pb-2">
      <ContentIndent font="main-ui-action">
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          width="fit"
          height="fit"
          gap={1}
        >
          {voiceProviderSupports(providerType, "stt") && (
            <Badge title={t("providerCard.capabilities.stt")} />
          )}
          {voiceProviderSupports(providerType, "tts") && (
            <Badge title={t("providerCard.capabilities.tts")} />
          )}
        </Section>
      </ContentIndent>
    </div>
  );
}

interface ExistingVoiceProviderCardProps {
  provider: VoiceProviderView;
  hasAlternatives: boolean;
}

function ExistingVoiceProviderCard({
  provider,
  hasAlternatives,
}: ExistingVoiceProviderCardProps) {
  const t = useTranslations("admin.languageModels");
  const tVoice = useTranslations("admin.voice");
  const defaultSttBadge = useLabelBadge("defaultStt");
  const defaultTtsBadge = useLabelBadge("defaultTts");
  const badges = [
    ...(provider.is_default_stt ? [defaultSttBadge] : []),
    ...(provider.is_default_tts ? [defaultTtsBadge] : []),
  ];
  const setupModal = useCreateModal();
  const disconnectModal = useCreateModal();
  const detail = getVoiceProviderDetail(provider.provider_type);

  return (
    <>
      <setupModal.Provider>
        <VoiceProviderSetupModal
          providerType={provider.provider_type}
          existingProvider={provider}
          mode="provider"
          onSuccess={() => setupModal.toggle(false)}
        />
      </setupModal.Provider>

      <disconnectModal.Provider>
        <VoiceDisconnectModal
          disconnectTarget={{
            providerId: provider.id,
            providerLabel: detail.label,
            providerType: provider.provider_type,
          }}
          hasAlternatives={hasAlternatives}
          onSuccess={() => undefined}
        />
      </disconnectModal.Provider>

      <Hoverable.Root
        group="ExistingVoiceProviderCard"
        interaction={disconnectModal.isOpen ? "hover" : "rest"}
      >
        <SelectCard
          state="filled"
          padding={2}
          rounding={4}
          aria-label={tVoice("providerCard.ariaLabel", {
            provider: detail.label,
          })}
          data-provider-card=""
          onClick={() => setupModal.toggle(true)}
        >
          <Section gap={0} alignItems="stretch" height="fit">
            <ContentAction
              font="main-ui-action"
              icon={detail.icon}
              title={detail.label}
              titleMaxLines={1}
              padding={2}
              badge={badges.length > 0 ? badges : undefined}
              rightChildren={
                <Section flexDirection="row" width="fit" height="fit" gap={0}>
                  <Hoverable.Item
                    group="ExistingVoiceProviderCard"
                    variant="appear-on-hover"
                  >
                    <Button
                      icon={SvgTrash}
                      prominence="tertiary"
                      aria-label={t("providerCard.deleteButton.ariaLabel", {
                        provider: detail.label,
                      })}
                      onClick={(e) => {
                        e.stopPropagation();
                        disconnectModal.toggle(true);
                      }}
                    />
                  </Hoverable.Item>
                  <Button
                    icon={SvgSettings}
                    prominence="tertiary"
                    aria-label={t("providerCard.editButton.ariaLabel", {
                      provider: detail.label,
                    })}
                    onClick={(e) => {
                      e.stopPropagation();
                      setupModal.toggle(true);
                    }}
                  />
                </Section>
              }
            />
            <VoiceCapabilityBadges providerType={provider.provider_type} />
          </Section>
        </SelectCard>
      </Hoverable.Root>
    </>
  );
}

interface NewVoiceProviderCardProps {
  providerType: string;
}

function NewVoiceProviderCard({ providerType }: NewVoiceProviderCardProps) {
  const t = useTranslations("admin.languageModels");
  const tVoice = useTranslations("admin.voice");
  const setupModal = useCreateModal();
  const detail = getVoiceProviderDetail(providerType);

  return (
    <SelectCard
      state="empty"
      padding={2}
      rounding={4}
      aria-label={tVoice("providerCard.ariaLabel", {
        provider: detail.label,
      })}
      data-provider-card=""
      onClick={() => setupModal.toggle(true)}
    >
      <Section gap={0} alignItems="stretch" height="fit">
        <ContentAction
          font="main-ui-action"
          icon={detail.icon}
          title={detail.label}
          titleMaxLines={1}
          padding={2}
          rightChildren={
            <Button
              rightIcon={SvgArrowExchange}
              prominence="tertiary"
              tabIndex={-1}
              onClick={(e) => {
                e.stopPropagation();
                setupModal.toggle(true);
              }}
            >
              {t("newProviderCard.connectButton.label")}
            </Button>
          }
        />
        <VoiceCapabilityBadges providerType={providerType} />
      </Section>
      <setupModal.Provider>
        <VoiceProviderSetupModal
          providerType={providerType}
          existingProvider={null}
          mode="provider"
          onSuccess={() => setupModal.toggle(false)}
        />
      </setupModal.Provider>
    </SelectCard>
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
      data-provider-card=""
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
            // The card is the tab stop; the button only repeats its action.
            tabIndex={-1}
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
        data-provider-card=""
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
              tabIndex={-1}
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
// AIProvidersPage — connect, edit and remove providers
// ============================================================================

export default function AIProvidersPage() {
  const t = useTranslations("admin.languageModels");
  const adminRouteTitle = useAdminRouteTitle();
  const settings = useSettings();
  const { llmProviders: existingLlmProviders, defaultText } =
    useAdminLanguageModels();
  const { defaultConfig: defaultImageConfig } = useImageGenerationConfigs();
  const { llmProviders: imageModelProviders } =
    useAdminLanguageModelsWithImageModels();
  const isConfigurationDisabled = usePHFeatureFlag(
    PHFeatureFlag.LANGUAGE_MODEL_CONFIGURATION_DISABLED
  );
  // Voice providers need full admin access; others see the section disabled.
  const { isAdmin } = useUser();
  const tVoice = useTranslations("admin.voice");
  const { providers: voiceProviders } = useVoiceProviders(isAdmin);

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

  const [rawQuery, setQuery] = useState("");
  const query = useDeferredValue(rawQuery).trim().toLowerCase();
  const search = useSearchableGrid({
    query: rawQuery,
    setQuery,
    itemSelector: "[data-provider-card]",
  });
  const { gridRef } = search;
  const getProviderNames = useProviderNames();
  // A provider matches on its product, its company, or the name it was saved
  // under.
  function matchesQuery(
    providerName: string,
    savedName?: string | null
  ): boolean {
    if (query === "") return true;
    const { productName, companyName } = getProviderNames(
      getProvider(providerName)
    );
    return [productName, companyName, savedName ?? ""].some((name) =>
      name.toLowerCase().includes(query)
    );
  }

  const chatProviderCount = (existingLlmProviders ?? []).filter(
    (provider) => !getProvider(provider.provider).decisionOnly
  ).length;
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

  const visibleProviders = sortedProviders.filter((provider) =>
    matchesQuery(provider.provider, provider.name)
  );
  const visibleGroups = providerGroups
    .map((group) => ({
      ...group,
      providerNames: group.providerNames.filter((name) => matchesQuery(name)),
      includeCustom: group.includeCustom && matchesQuery("custom"),
    }))
    .filter((group) => group.providerNames.length > 0 || group.includeCustom);
  // A voice provider matches on its label.
  function matchesVoiceQuery(providerType: string): boolean {
    return (
      query === "" ||
      getVoiceProviderDetail(providerType).label.toLowerCase().includes(query)
    );
  }
  const connectedVoiceProviders = voiceProviders.filter((p) => !!p.api_key);
  const visibleVoiceProviders = connectedVoiceProviders.filter((p) =>
    matchesVoiceQuery(p.provider_type)
  );
  // One provider per type: a connected type leaves the Voice group.
  const visibleNewVoiceTypes = VOICE_PROVIDER_TYPES.filter(
    (type) =>
      !connectedVoiceProviders.some((p) => p.provider_type === type) &&
      matchesVoiceQuery(type)
  );
  const hasNoProviders =
    sortedProviders.length === 0 && connectedVoiceProviders.length === 0;
  const hasResults =
    visibleProviders.length > 0 ||
    visibleVoiceProviders.length > 0 ||
    visibleGroups.length > 0 ||
    visibleNewVoiceTypes.length > 0;

  return (
    <SettingsLayouts.Root loading={!existingLlmProviders}>
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("pages.aiProviders.description")}
      >
        <GridSearchInput
          search={search}
          value={rawQuery}
          onChange={setQuery}
          item={t("search.item")}
        />
      </SettingsLayouts.Header>

      <SettingsLayouts.Body>
        {!hasResults ? (
          <NoResults item={t("search.item")} />
        ) : (
          // Arrow keys move between the cards of every section below.
          <Section ref={gridRef} gap={8} alignItems="stretch" height="fit">
            {/* ── Available Providers, or a notice while none is connected ── */}
            {visibleProviders.length > 0 || visibleVoiceProviders.length > 0 ? (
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

                <Section gap={2} alignItems="stretch" height="fit">
                  {visibleProviders.map((provider) => (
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
                  {visibleVoiceProviders.map((provider) => (
                    <ExistingVoiceProviderCard
                      key={`voice-${provider.id}`}
                      provider={provider}
                      hasAlternatives={connectedVoiceProviders.some(
                        (p) => p.id !== provider.id
                      )}
                    />
                  ))}
                </Section>
              </Section>
            ) : (
              hasNoProviders &&
              query === "" && (
                <MessageCard
                  variant="info"
                  title={t("availableProviders.empty.title")}
                  description={t("availableProviders.empty.description", {
                    appName: settings.appName,
                  })}
                />
              )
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
              <Section gap={8} alignItems="stretch" height="fit">
                {visibleGroups.map((group) => (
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
                        <NewCustomProviderCard
                          isFirstProvider={isFirstProvider}
                        />
                      )}
                    </CardGrid>
                  </Section>
                ))}

                {/* ── Voice: speech-to-text and text-to-speech providers ── */}
                {visibleNewVoiceTypes.length > 0 && (
                  <Section
                    gap={3}
                    height="fit"
                    alignItems="stretch"
                    justifyContent="start"
                  >
                    <Text font="main-ui-action" color="text-03">
                      {t("groups.voice.title")}
                    </Text>
                    <Disabled
                      disabled={!isAdmin}
                      tooltip={tVoice("adminOnlyTooltip")}
                      tooltipAlign="follow"
                    >
                      <CardGrid>
                        {visibleNewVoiceTypes.map((type) => (
                          <NewVoiceProviderCard
                            key={type}
                            providerType={type}
                          />
                        ))}
                      </CardGrid>
                    </Disabled>
                  </Section>
                )}
              </Section>
            </Disabled>
          </Section>
        )}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
