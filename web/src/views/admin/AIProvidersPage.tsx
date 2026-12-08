"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import {
  CAPABILITY_ORDER,
  CapabilityBadge,
  type Capability,
} from "@/lib/languageModels/capabilities";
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
  toast,
  Section,
} from "@opal/layouts";
import { Button, MessageCard, SelectCard, Text } from "@opal/components";
import { Hoverable, Disabled } from "@opal/core";
import { SvgArrowExchange, SvgSettings, SvgTrash } from "@opal/icons";
import { SettingsLayouts } from "@opal/layouts";
import { useSearchableGrid } from "@opal/hooks";
import { GridSearchInput, NoResults } from "@/lib/common/components";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  getProvider,
  getProviderModal,
  holdsAllModels,
  providerPurpose,
  sectionProductName,
} from "@/lib/languageModels/utils";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { deleteLlmProvider, updateDefaults } from "@/lib/languageModels/svc";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ConfirmationModalLayout } from "@opal/layouts";
import { useCreateModal } from "@opal/components";
import {
  LLMProviderName,
  type LLMProviderPurpose,
  type LLMProviderView,
} from "@/lib/languageModels/types";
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

const route = ADMIN_ROUTES.AI_PROVIDERS;

// The "Add Provider" area is split into labeled groups. Provider names must
// match the backend's WELL_KNOWN_PROVIDER_NAMES (minus any that lack a
// dedicated modal); order within each group controls display order.
interface ProviderGroup {
  id: string;
  title: string;
  description?: string;
  emphasis?: boolean;
  providers: ProviderOffering[];
  // Append the custom-provider card to this group.
  includeCustom?: boolean;
}

// One card: a provider type and the section it connects, which picks the
// modal. A type that serves several sections has one card, for its merged
// provider, whose modal lists all of its models.
interface ProviderOffering {
  name: string;
  purpose: LLMProviderPurpose;
}

function offerings(
  purpose: LLMProviderPurpose,
  names: string[]
): ProviderOffering[] {
  return names.map((name) => ({ name, purpose }));
}

// ============================================================================
// ExistingProviderCard — card for configured (existing) providers
// ============================================================================

interface ExistingProviderCardProps {
  provider: LLMProviderView;
  isDefaultText: boolean;
  isDefaultImage: boolean;
  isDefaultStt: boolean;
  isDefaultTts: boolean;
  isLastProvider: boolean;
}

function ExistingProviderCard({
  provider,
  isDefaultText,
  isDefaultImage,
  isDefaultStt,
  isDefaultTts,
  isLastProvider,
}: ExistingProviderCardProps) {
  const t = useTranslations("admin.languageModels");
  const defaultCapabilities: Capability[] = [
    ...(isDefaultText ? ["chat" as const] : []),
    ...(isDefaultImage ? ["image" as const] : []),
    ...(isDefaultStt ? ["stt" as const] : []),
    ...(isDefaultTts ? ["tts" as const] : []),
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

  const purpose = providerPurpose(provider);
  const providerEntry = getProvider(provider.provider, provider);
  const { icon } = providerEntry;
  const Modal = getProviderModal(provider.provider, purpose, provider);
  const providerNames = useProviderNames()(providerEntry);
  const { companyName } = providerNames;
  const displayName =
    provider.name ||
    sectionProductName(providerEntry, providerNames.productName, purpose);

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
          <Section gap={0} alignItems="stretch" height="fit">
            <ContentAction
              font="main-ui-action"
              icon={icon}
              title={displayName}
              description={companyName}
              titleMaxLines={1}
              descriptionMaxLines={1}
              padding={2}
              rightChildren={
                // The actions, with the defaults this provider holds under them.
                <Section width="fit" height="fit" alignItems="end" gap={0}>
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
                      // Does what clicking the card does, so the card is the
                      // tab stop.
                      tabIndex={-1}
                      aria-label={t("providerCard.editButton.ariaLabel", {
                        provider: displayName,
                      })}
                      onClick={(e) => {
                        e.stopPropagation();
                        setIsOpen(true);
                      }}
                    />
                  </Section>
                  {defaultCapabilities.length > 0 && (
                    <Section
                      flexDirection="row"
                      justifyContent="end"
                      width="fit"
                      height="fit"
                      gap={0.25}
                      wrap
                      // The badges' end edge lines up with the action icons,
                      // which sit 0.375rem inside their 1.75rem buttons.
                      padding={[0, 1.5, 1, 1.5]}
                    >
                      {CAPABILITY_ORDER.filter((capability) =>
                        defaultCapabilities.includes(capability)
                      ).map((capability) => (
                        <CapabilityBadge
                          key={capability}
                          capability={capability}
                        />
                      ))}
                    </Section>
                  )}
                </Section>
              }
            />
          </Section>
        </SelectCard>
      </Hoverable.Root>
    </>
  );
}

interface NewProviderCardProps {
  providerName: string;
  isFirstProvider: boolean;
  /** The section the card connects. A voice card shows the voice product
   *  name. */
  purpose: LLMProviderPurpose;
}

function NewProviderCard({
  providerName,
  isFirstProvider,
  purpose,
}: NewProviderCardProps) {
  const t = useTranslations("admin.languageModels");
  const providerModal = useCreateModal();
  const setIsOpen = providerModal.toggle;
  const providerEntry = getProvider(providerName);
  const { icon } = providerEntry;
  const Modal = getProviderModal(providerName, purpose);
  const names = useProviderNames()(providerEntry);
  // A merged provider's card keeps the type's own name ("GPT"), not a
  // section's product name.
  const productName = holdsAllModels(providerName, purpose)
    ? names.productName
    : sectionProductName(providerEntry, names.productName, purpose);
  const { companyName } = names;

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

export default function AIProvidersPage() {
  const t = useTranslations("admin.languageModels");
  const adminRouteTitle = useAdminRouteTitle();
  const settings = useSettings();
  const {
    llmProviders: existingLlmProviders,
    defaultText,
    defaultStt,
    defaultTts,
  } = useAdminLanguageModels();
  const { defaultConfig: defaultImageConfig } = useImageGenerationConfigs();
  const { llmProviders: imageModelProviders } =
    useAdminLanguageModelsWithImageModels();
  const isConfigurationDisabled = usePHFeatureFlag(
    PHFeatureFlag.LANGUAGE_MODEL_CONFIGURATION_DISABLED
  );

  const providerGroups = useMemo<ProviderGroup[]>(
    () => [
      {
        id: "addProvider",
        title: t("groups.addProvider.title"),
        description: t("groups.addProvider.description", {
          appName: settings.appName,
        }),
        emphasis: true,
        // The providers to connect directly, decision ones too. OpenAI and Zoom
        // each have one card for all of their models.
        providers: [
          ...offerings("chat", [
            LLMProviderName.OPENAI,
            LLMProviderName.ANTHROPIC,
            LLMProviderName.VERTEX_AI,
            LLMProviderName.BEDROCK,
            LLMProviderName.AZURE,
          ]),
          ...offerings("decision", [LLMProviderName.TYPESAFE]),
          ...offerings("voice", [LLMProviderName.ZOOM_AI]),
        ],
      },
      {
        id: "gateways",
        title: t("groups.gateways.title"),
        providers: offerings("chat", [
          LLMProviderName.OPENROUTER,
          LLMProviderName.LITELLM_PROXY,
          LLMProviderName.PORTKEY,
          LLMProviderName.VERCEL_AI_GATEWAY,
          LLMProviderName.TRUEFOUNDRY,
          LLMProviderName.NEBIUS_TOKENFACTORY,
          LLMProviderName.BIFROST,
        ]),
      },
      {
        id: "selfHosted",
        title: t("groups.selfHosted.title"),
        providers: offerings("chat", [
          LLMProviderName.OLLAMA_CHAT,
          LLMProviderName.LM_STUDIO,
          LLMProviderName.OPENAI_COMPATIBLE,
        ]),
        includeCustom: true,
      },
      {
        id: "voice",
        title: t("groups.voice.title"),
        // Voice-only providers. Zoom serves decisions too, so it stays above.
        providers: offerings("voice", [
          LLMProviderName.ELEVENLABS,
          LLMProviderName.AZURE_SPEECH,
        ]),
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
    savedName: string | null,
    purpose: LLMProviderPurpose
  ): boolean {
    if (query === "") return true;
    const entry = getProvider(providerName);
    const { productName, companyName } = getProviderNames(entry);
    // The card's own title first; the section name stays a search alias.
    return [
      holdsAllModels(providerName, purpose) ? productName : "",
      sectionProductName(entry, productName, purpose),
      companyName,
      savedName ?? "",
    ].some((name) => name.toLowerCase().includes(query));
  }

  function isChatProvider(provider: LLMProviderView): boolean {
    return providerPurpose(provider) === "chat";
  }
  const chatProviderCount = (existingLlmProviders ?? []).filter(
    isChatProvider
  ).length;
  // The next chat provider sets the chat default while none is set. A row
  // that holds only voice models (an OpenAI row can) sets none, and the
  // listing pages each row's models, so the default is the reliable signal.
  // A default pointing at a provider that is gone counts as unset.
  const isFirstProvider =
    existingLlmProviders !== undefined &&
    !existingLlmProviders.some(
      (provider) => provider.id === defaultText?.provider_id
    );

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
    matchesQuery(provider.provider, provider.name, providerPurpose(provider))
  );
  const visibleGroups = providerGroups
    .map((group) => ({
      ...group,
      providers: group.providers.filter(({ name, purpose }) =>
        matchesQuery(name, null, purpose)
      ),
      includeCustom:
        group.includeCustom && matchesQuery("custom", null, "chat"),
    }))
    .filter((group) => group.providers.length > 0 || group.includeCustom);
  const hasNoProviders = sortedProviders.length === 0;
  const hasResults = visibleProviders.length > 0 || visibleGroups.length > 0;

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
          <Section ref={gridRef} gap={8} alignItems="stretch" height="fit">
            {visibleProviders.length > 0 ? (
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
                      isDefaultStt={defaultStt?.provider_id === provider.id}
                      isDefaultTts={defaultTts?.provider_id === provider.id}
                      isLastProvider={
                        chatProviderCount === 1 && isChatProvider(provider)
                      }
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

            {isConfigurationDisabled && (
              <MessageCard
                title={t("configurationDisabled.title")}
                description={t("configurationDisabled.description")}
              />
            )}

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
                      {group.providers.map(({ name, purpose }) => (
                        <NewProviderCard
                          key={`${purpose}:${name}`}
                          providerName={name}
                          // Only a chat provider can become the chat default.
                          isFirstProvider={
                            isFirstProvider && purpose === "chat"
                          }
                          purpose={purpose}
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
              </Section>
            </Disabled>
          </Section>
        )}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
