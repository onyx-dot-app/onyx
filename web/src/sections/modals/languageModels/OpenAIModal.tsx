"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  LLMProviderFormProps,
  LLMProviderName,
} from "@/lib/languageModels/types";
import {
  useInitialValues,
  buildValidationSchema,
} from "@/sections/modals/languageModels/utils";
import { submitProvider } from "@/sections/modals/languageModels/svc";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  APIKeyField,
  ModelSelectionField,
  DisplayNameField,
  ModelAccessField,
  ModalWrapper,
} from "@/sections/modals/languageModels/shared";
import {
  DefaultVoiceField,
  toVoiceRequestValues,
  voiceInitialValues,
  voiceValidationShape,
} from "@/sections/modals/languageModels/voice";
import { InputDivider } from "@opal/layouts";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { getProvider } from "@/lib/languageModels/utils";

/**
 * OpenAI's one provider: its chat, decision and voice (Whisper & TTS) models
 * in one list, with the voice settings. Older OpenAI decision and voice rows
 * keep their own modals.
 */
export default function OpenAIModal({
  variant = "llm-configuration",
  existingLlmProvider,
  shouldMarkAsDefault,
  onOpenChange,
  onSuccess,
  analyticsSource,
}: LLMProviderFormProps) {
  const t = useTranslations("admin.languageModels.modals");
  const tVoice = useTranslations("admin.voice");
  const isOnboarding = variant === "onboarding";
  const voiceEntry = getProvider(LLMProviderName.OPENAI).voice;
  const { mutate } = useSWRConfig();

  const onClose = () => onOpenChange?.(false);

  const initialValues = {
    ...useInitialValues(
      isOnboarding,
      LLMProviderName.OPENAI,
      existingLlmProvider
    ),
    ...voiceInitialValues(LLMProviderName.OPENAI, existingLlmProvider),
  };

  const validationSchema = buildValidationSchema(t, isOnboarding, {
    apiKey: true,
    extra: voiceValidationShape(
      tVoice,
      t,
      LLMProviderName.OPENAI,
      !!existingLlmProvider
    ),
  });
  // The voice settings fold into `voice_config`, as the voice modal saves them.
  const toRequest = (formValues: typeof initialValues) =>
    toVoiceRequestValues(
      formValues,
      LLMProviderName.OPENAI,
      existingLlmProvider
    );

  return (
    <ModalWrapper
      providerName={LLMProviderName.OPENAI}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        await submitProvider({
          t,
          analyticsSource:
            analyticsSource ??
            (isOnboarding
              ? LLMProviderConfiguredSource.CHAT_ONBOARDING
              : LLMProviderConfiguredSource.ADMIN_PAGE),
          providerName: LLMProviderName.OPENAI,
          values: toRequest(values),
          initialValues: toRequest(initialValues),
          existingLlmProvider,
          shouldMarkAsDefault,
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
      <APIKeyField providerName="OpenAI" />

      {!isOnboarding && (
        <>
          <InputDivider />
          <DisplayNameField />
        </>
      )}

      <InputDivider />
      <ModelSelectionField shouldShowAutoUpdateToggle />

      {voiceEntry && (
        <DefaultVoiceField
          providerName={LLMProviderName.OPENAI}
          entry={voiceEntry}
          companyName="OpenAI"
        />
      )}

      {!isOnboarding && (
        <>
          <InputDivider />
          <ModelAccessField />
        </>
      )}
    </ModalWrapper>
  );
}
