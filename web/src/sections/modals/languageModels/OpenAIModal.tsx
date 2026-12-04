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
import { InputDivider } from "@opal/layouts";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { getProvider } from "@/lib/languageModels/utils";
import {
  DefaultVoiceField,
  toVoiceRequestValues,
  voiceInitialValues,
} from "@/sections/modals/languageModels/voice";

export default function OpenAIModal({
  variant = "llm-configuration",
  existingLlmProvider,
  shouldMarkAsDefault,
  onOpenChange,
  onSuccess,
  analyticsSource,
}: LLMProviderFormProps) {
  const t = useTranslations("admin.languageModels.modals");
  const isOnboarding = variant === "onboarding";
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
  const voiceEntry = getProvider(LLMProviderName.OPENAI).voice;

  const validationSchema = buildValidationSchema(t, isOnboarding, {
    apiKey: true,
  });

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
          values: toVoiceRequestValues(
            values,
            LLMProviderName.OPENAI,
            existingLlmProvider
          ),
          initialValues: toVoiceRequestValues(
            initialValues,
            LLMProviderName.OPENAI,
            existingLlmProvider
          ),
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

      {!isOnboarding && voiceEntry && (
        <DefaultVoiceField
          providerName={LLMProviderName.OPENAI}
          entry={voiceEntry}
          companyName="OpenAI"
          withDivider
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
