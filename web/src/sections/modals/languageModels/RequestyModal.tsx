"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { useFormikContext } from "formik";
import { InputDivider, toast } from "@opal/layouts";
import {
  LLMProviderFormProps,
  LLMProviderName,
  LLMProviderView,
} from "@/lib/languageModels/types";
import { fetchRequestyModels } from "@/lib/languageModels/svc";
import {
  useInitialValues,
  buildValidationSchema,
  BaseLLMFormValues,
} from "@/sections/modals/languageModels/utils";
import { submitProvider } from "@/sections/modals/languageModels/svc";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  APIKeyField,
  APIBaseField,
  ModelSelectionField,
  DisplayNameField,
  ModelAccessField,
  ModalWrapper,
} from "@/sections/modals/languageModels/shared";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";

const DEFAULT_API_BASE = "https://router.requesty.ai/v1";

interface RequestyModalValues extends BaseLLMFormValues {
  api_key: string;
  api_base: string;
}

interface RequestyModalInternalsProps {
  existingLlmProvider: LLMProviderView | undefined;
}

function RequestyModalInternals({
  existingLlmProvider,
}: RequestyModalInternalsProps) {
  const t = useTranslations("admin.languageModels.modals");
  const formikProps = useFormikContext<RequestyModalValues>();

  // Both model lists are public, so models list before a key is entered.
  const canFetch = !!formikProps.values.api_base;

  const handleFetchModels = async (signal: AbortSignal) => {
    const { models, error } = await fetchRequestyModels({
      api_base: formikProps.values.api_base,
      api_key: formikProps.values.api_key,
      provider_id: existingLlmProvider?.id ?? undefined,
      signal,
    });
    if (error) {
      throw new Error(error);
    }
    return models;
  };

  return (
    <>
      <APIBaseField
        subDescription={t("requesty.apiBaseField.description")}
        placeholder={t("requesty.apiBaseField.placeholder")}
      />

      <APIKeyField providerName="Requesty" />

      <InputDivider />
      <DisplayNameField />

      <InputDivider />
      <ModelSelectionField
        shouldShowAutoUpdateToggle={false}
        onRefetch={canFetch ? handleFetchModels : undefined}
      />

      <InputDivider />
      <ModelAccessField />
    </>
  );
}

export default function RequestyModal({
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

  const initialValues: RequestyModalValues = {
    ...useInitialValues(LLMProviderName.REQUESTY, existingLlmProvider),
    api_base: existingLlmProvider?.api_base ?? DEFAULT_API_BASE,
  } as RequestyModalValues;

  const validationSchema = buildValidationSchema(t, isOnboarding, {
    apiKey: true,
    apiBase: true,
  });

  return (
    <ModalWrapper
      providerName={LLMProviderName.REQUESTY}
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
          providerName: LLMProviderName.REQUESTY,
          values,
          initialValues,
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
      <RequestyModalInternals
        existingLlmProvider={existingLlmProvider}
      />
    </ModalWrapper>
  );
}
