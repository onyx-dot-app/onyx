"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { useFormikContext } from "formik";
import * as Yup from "yup";
import { InputDivider } from "@opal/layouts";
import {
  fetchOpenRouterModels,
  fetchTypeSafeModels,
  fetchVercelAIGatewayModels,
} from "@/lib/languageModels/svc";
import { getProvider } from "@/lib/languageModels/utils";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  LLMProviderName,
  type LLMProviderFormProps,
  type LLMProviderView,
  type ModelConfiguration,
} from "@/lib/languageModels/types";
import {
  APIBaseField,
  APIKeyField,
  DisplayNameField,
  ModalWrapper,
  ModelSelectionField,
} from "@/sections/modals/languageModels/shared";
import { APISecretField } from "@/sections/modals/languageModels/voice";
import {
  buildValidationSchema,
  useInitialValues,
  type BaseLLMFormValues,
} from "@/sections/modals/languageModels/utils";
import {
  decisionProviderRequests,
  submitProvider,
} from "@/sections/modals/languageModels/svc";

/** The types whose decision row a modal sets up. */
export type DecisionProviderName =
  | LLMProviderName.OPENAI
  | LLMProviderName.OPENROUTER
  | LLMProviderName.VERCEL_AI_GATEWAY
  | LLMProviderName.ZOOM_AI
  | LLMProviderName.TYPESAFE
  | LLMProviderName.NACE;

/** The default API base of a type whose decision API takes one. */
function defaultApiBase(
  providerName: DecisionProviderName
): string | undefined {
  switch (providerName) {
    case LLMProviderName.OPENROUTER:
      return "https://openrouter.ai/api/v1";
    case LLMProviderName.VERCEL_AI_GATEWAY:
      return "https://ai-gateway.vercel.sh/v1";
    default:
      return undefined;
  }
}

interface DecisionModelsFieldProps {
  providerName: DecisionProviderName;
  existingLlmProvider: LLMProviderView | undefined;
}

/** The decision models, which a type with model discovery can refetch once
 *  its credentials are in. */
function DecisionModelsField({
  providerName,
  existingLlmProvider,
}: DecisionModelsFieldProps) {
  const { values } = useFormikContext<BaseLLMFormValues>();
  const providerId = existingLlmProvider?.id;

  // The edit form holds the masked stored key; with the provider id the
  // backend swaps in the stored one.
  async function fetchDecisionModels(
    signal: AbortSignal
  ): Promise<ModelConfiguration[]> {
    if (providerName === LLMProviderName.TYPESAFE) {
      return fetchTypeSafeModels({
        api_key: values.api_key,
        provider_id: providerId,
        signal,
      });
    }
    const fetchModels =
      providerName === LLMProviderName.VERCEL_AI_GATEWAY
        ? fetchVercelAIGatewayModels
        : fetchOpenRouterModels;
    const { models, error } = await fetchModels({
      api_key: values.api_key,
      api_base: values.api_base,
      provider_id: providerId,
      signal,
    });
    if (error) throw new Error(error);
    return models;
  }

  const hasDiscovery =
    providerName === LLMProviderName.TYPESAFE ||
    providerName === LLMProviderName.OPENROUTER ||
    providerName === LLMProviderName.VERCEL_AI_GATEWAY;
  const canFetch =
    hasDiscovery &&
    !!values.api_key &&
    (defaultApiBase(providerName) === undefined || !!values.api_base);

  return (
    <ModelSelectionField
      shouldShowAutoUpdateToggle={false}
      onRefetch={canFetch ? fetchDecisionModels : undefined}
    />
  );
}

export interface DecisionProviderModalProps extends LLMProviderFormProps {
  providerName: DecisionProviderName;
}

/**
 * A decision provider: a row that holds only decision models. It is the
 * standard provider modal, saved through the decision provider API. API
 * fields first, then the display name and the models.
 */
export default function DecisionProviderModal({
  providerName,
  existingLlmProvider,
  onOpenChange,
  onSuccess,
  analyticsSource,
}: DecisionProviderModalProps) {
  const t = useTranslations("admin.languageModels.modals");
  const { mutate } = useSWRConfig();
  const entry = getProvider(providerName);
  const isZoom = providerName === LLMProviderName.ZOOM_AI;
  const apiBaseDefault = defaultApiBase(providerName);
  const onClose = () => onOpenChange?.(false);

  const initialValues = {
    ...useInitialValues(providerName, existingLlmProvider, "decision"),
    // Decision rows never follow a catalog.
    is_auto_mode: false,
    api_base: existingLlmProvider?.api_base ?? apiBaseDefault,
    ...(isZoom && { api_secret: existingLlmProvider?.api_secret ?? "" }),
  };

  const validationSchema = buildValidationSchema(t, false, {
    apiKey: true,
    apiBase: apiBaseDefault !== undefined,
    extra:
      isZoom && !existingLlmProvider
        ? {
            api_secret: Yup.string().required(
              t("validation.apiSecretRequired")
            ),
          }
        : undefined,
  });

  return (
    <ModalWrapper
      providerName={providerName}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      purpose="decision"
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        await submitProvider({
          t,
          analyticsSource:
            analyticsSource ?? LLMProviderConfiguredSource.ADMIN_PAGE,
          providerName,
          values,
          initialValues,
          existingLlmProvider,
          setStatus,
          setSubmitting,
          onClose,
          requests: decisionProviderRequests,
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
      {providerName === LLMProviderName.OPENROUTER && (
        <APIBaseField
          subDescription={t("openRouter.apiBaseField.description")}
          placeholder={t("openRouter.apiBaseField.placeholder")}
        />
      )}
      {providerName === LLMProviderName.VERCEL_AI_GATEWAY && (
        <APIBaseField
          subDescription={t("vercelAiGateway.apiBaseField.description")}
          placeholder={t("vercelAiGateway.apiBaseField.placeholder")}
        />
      )}
      <APIKeyField providerName={entry.companyName} />
      {isZoom && entry.voice && (
        <APISecretField entry={entry.voice} companyName={entry.companyName} />
      )}

      <InputDivider />
      <DisplayNameField />

      <InputDivider />
      <DecisionModelsField
        providerName={providerName}
        existingLlmProvider={existingLlmProvider}
      />
    </ModalWrapper>
  );
}
