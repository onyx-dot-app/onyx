"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  LLMProviderName,
  type LLMProviderFormProps,
  type ModelConfiguration,
} from "@/lib/languageModels/types";
import { useWellKnownLLMProvider } from "@/lib/languageModels/hooks";
import {
  useInitialValues,
  buildValidationSchema,
} from "@/sections/modals/languageModels/utils";
import { submitProvider } from "@/sections/modals/languageModels/svc";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  APIKeyField,
  DisplayNameField,
  ModalWrapper,
  ModelSelectionField,
} from "@/sections/modals/languageModels/shared";
import {
  APISecretField,
  DefaultVoiceField,
  SpokenLanguageField,
  SpokenLanguagesField,
  TargetUriField,
  toVoiceRequestValues,
  voiceInitialValues,
  voiceValidationShape,
} from "@/sections/modals/languageModels/voice";
import { InputDivider } from "@opal/layouts";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { getProvider } from "@/lib/languageModels/utils";

export interface VoiceProviderModalProps extends LLMProviderFormProps {
  providerName:
    | LLMProviderName.AZURE_SPEECH
    | LLMProviderName.ELEVENLABS
    | LLMProviderName.ZOOM_AI;
}

/**
 * A provider whose models include voice models and no chat models: Azure
 * Speech, ElevenLabs, and Zoom (Zoom AI Decisions and Zoom Scribe on one key
 * and secret). API fields first, then the display name, the models and the
 * voice settings.
 *
 * Zoom's decision models are selected by their decision capability, not by
 * visibility, so the form shows a decision model as checked while it has
 * the capability and the save sends the check as `supports_decisions`.
 */
export default function VoiceProviderModal({
  providerName,
  existingLlmProvider,
  onOpenChange,
  onSuccess,
  analyticsSource,
}: VoiceProviderModalProps) {
  const t = useTranslations("admin.languageModels.modals");
  const tVoice = useTranslations("admin.voice");
  const tDecision = useTranslations("admin.decisionModels");
  const { mutate } = useSWRConfig();
  const entry = getProvider(providerName);
  const voiceEntry = entry.voice;
  const isZoom = providerName === LLMProviderName.ZOOM_AI;
  const onClose = () => onOpenChange?.(false);

  const { wellKnownLLMProvider } = useWellKnownLLMProvider(providerName);
  const decisionNames = new Set(
    (wellKnownLLMProvider?.known_models ?? [])
      .filter((model) => model.supports_decisions)
      .map((model) => model.name)
  );
  const baseValues = useInitialValues(false, providerName, existingLlmProvider);
  // Zoom's decision rows: checked while they hold the decision capability,
  // and all checked on a new connection.
  function toFormModel(model: ModelConfiguration): ModelConfiguration {
    if (!decisionNames.has(model.name)) return model;
    return {
      ...model,
      is_visible: existingLlmProvider ? !!model.supports_decisions : true,
      supports_decisions: true,
    };
  }
  const initialValues = {
    ...baseValues,
    // Voice and decision providers never follow the chat catalog.
    is_auto_mode: false,
    model_configurations: baseValues.model_configurations.map(toFormModel),
    ...voiceInitialValues(providerName, existingLlmProvider),
  };

  const validationSchema = buildValidationSchema(t, false, {
    apiKey: true,
    extra: voiceValidationShape(tVoice, providerName, !!existingLlmProvider),
  });

  /** The save's models: a decision row's check is its capability. */
  function toRequestModels(models: ModelConfiguration[]): ModelConfiguration[] {
    return models.map((model) =>
      decisionNames.has(model.name)
        ? { ...model, supports_decisions: model.is_visible, is_visible: false }
        : model
    );
  }

  return (
    <ModalWrapper
      providerName={providerName}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      description={isZoom ? tDecision("zoom.description") : undefined}
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        const toRequest = (formValues: typeof values) => {
          const request = toVoiceRequestValues(
            formValues,
            providerName,
            existingLlmProvider
          );
          return {
            ...request,
            model_configurations: toRequestModels(request.model_configurations),
          };
        };
        await submitProvider({
          t,
          analyticsSource:
            analyticsSource ?? LLMProviderConfiguredSource.ADMIN_PAGE,
          providerName,
          values: toRequest(values),
          initialValues: toRequest(initialValues),
          existingLlmProvider,
          setStatus,
          setSubmitting,
          onClose,
          onSuccess: async () => {
            if (onSuccess) {
              await onSuccess();
            } else {
              await refreshLlmProviderCaches(mutate);
            }
          },
        });
      }}
    >
      {providerName === LLMProviderName.AZURE_SPEECH && <TargetUriField />}
      <APIKeyField providerName={entry.companyName} />
      {isZoom && voiceEntry && (
        <APISecretField entry={voiceEntry} companyName={entry.companyName} />
      )}

      <InputDivider />
      <DisplayNameField />

      <InputDivider />
      <ModelSelectionField shouldShowAutoUpdateToggle={false} />

      {voiceEntry?.sttLanguages && (
        <>
          <InputDivider />
          <SpokenLanguagesField docsUrl={voiceEntry.sttLanguages.docsUrl} />
        </>
      )}
      {voiceEntry?.sttLanguageOptions && (
        <>
          <InputDivider />
          <SpokenLanguageField entry={voiceEntry} />
        </>
      )}
      {voiceEntry && (
        <DefaultVoiceField
          providerName={providerName}
          entry={voiceEntry}
          companyName={entry.companyName}
          withDivider={!voiceEntry.sttLanguages}
        />
      )}
    </ModalWrapper>
  );
}
