"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  LLMProviderName,
  type LLMProviderFormProps,
} from "@/lib/languageModels/types";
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
  SpeechTargetUriField,
  SpokenLanguagesField,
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
    | LLMProviderName.ZOOM_AI
    | LLMProviderName.OPENAI;
}

/**
 * A voice provider: a row that holds only speech-to-text and text-to-speech
 * models. Azure Speech and ElevenLabs serve only voice; OpenAI (Whisper & TTS)
 * and Zoom (Zoom Scribe) are voice rows apart from their chat or decision
 * rows, with their own key. API fields first, then the display name, the
 * models and the voice settings.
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
  const { mutate } = useSWRConfig();
  const entry = getProvider(providerName);
  const voiceEntry = entry.voice;
  const isZoom = providerName === LLMProviderName.ZOOM_AI;
  const onClose = () => onOpenChange?.(false);

  // A voice row shows no access fields. Its stored access goes back as it
  // was, since the save writes access with the rest of the row.
  const initialValues = {
    ...useInitialValues(false, providerName, existingLlmProvider, "voice"),
    // Voice providers never follow the chat catalog.
    is_auto_mode: false,
    ...voiceInitialValues(providerName, existingLlmProvider),
  };

  const validationSchema = buildValidationSchema(t, false, {
    apiKey: true,
    extra: voiceValidationShape(tVoice, t, providerName, !!existingLlmProvider),
  });

  return (
    <ModalWrapper
      providerName={providerName}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      purpose="voice"
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        const toRequest = (formValues: typeof values) => ({
          ...toVoiceRequestValues(
            formValues,
            providerName,
            existingLlmProvider
          ),
          purpose: "voice" as const,
        });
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
      {providerName === LLMProviderName.AZURE_SPEECH && (
        <SpeechTargetUriField />
      )}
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
        />
      )}
    </ModalWrapper>
  );
}
