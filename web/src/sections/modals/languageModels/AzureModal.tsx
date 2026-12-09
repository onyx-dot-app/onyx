"use client";

import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { useFormikContext } from "formik";
import { useMemo } from "react";
import {
  Content,
  InputDivider,
  InputPadder,
  Label,
  toast,
} from "@opal/layouts";
import { InputCheckboxField } from "@opal/form";
import type { IconFunctionComponent } from "@opal/types";
import {
  LLMProviderFormProps,
  LLMProviderName,
  LLMProviderView,
} from "@/lib/languageModels/types";
import { fetchAzureModels } from "@/lib/languageModels/svc";
import * as Yup from "yup";
import {
  useInitialValues,
  buildValidationSchema,
  BaseLLMFormValues,
  LlmModalsTranslator,
} from "@/sections/modals/languageModels/utils";
import { submitProvider } from "@/sections/modals/languageModels/svc";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  APIKeyField,
  DisplayNameField,
  ModelAccessField,
  ModelSelectionField,
  ModalWrapper,
  TargetUriField,
} from "@/sections/modals/languageModels/shared";
import {
  buildTargetUri,
  isAzureSpeechEndpoint,
  isValidAzureTargetUri,
  parseAzureTargetUri,
} from "@/lib/azureTargetUri";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { ImageGenerationProviderModel } from "@/lib/imageGeneration/types";

interface AzureModalValues extends BaseLLMFormValues {
  api_key: string;
  target_uri: string;
  api_base?: string;
  api_version?: string;
  deployment_name?: string | null;
  deployment_serves_images: boolean;
}

/** Whether the Target URI is an image model's deployment, so image calls use
 *  it rather than the model name. The checkbox stands in for the icon. */
function ImageDeploymentField() {
  const t = useTranslations("admin.languageModels.modals");
  const { target_uri: targetUri } = useFormikContext<AzureModalValues>().values;
  const title = t("azure.imageDeployment.title");
  const checkboxIcon = useMemo((): IconFunctionComponent => {
    function CheckboxIcon() {
      return (
        <InputCheckboxField
          name="deployment_serves_images"
          aria-label={title}
        />
      );
    }
    return CheckboxIcon;
  }, [title]);
  // Only a Target URI that names a deployment sends models to one
  // deployment; a resource endpoint lists each deployment as its own model.
  if (
    !targetUri ||
    !isValidAzureTargetUri(targetUri) ||
    !parseAzureTargetUri(targetUri).deploymentName
  ) {
    return null;
  }
  return (
    <InputPadder>
      <Label>
        <Content
          font="main-ui-action"
          icon={checkboxIcon}
          title={title}
          description={t("azure.imageDeployment.description")}
        />
      </Label>
    </InputPadder>
  );
}

interface AzureModelSelectionProps {
  existingLlmProvider: LLMProviderView | undefined;
}

function AzureModelSelection({
  existingLlmProvider,
}: AzureModelSelectionProps) {
  const t = useTranslations("admin.languageModels.modals");
  const formikProps = useFormikContext<AzureModalValues>();
  const { target_uri: targetUri, api_key: apiKey } = formikProps.values;
  const isValidEndpoint =
    !!targetUri &&
    isValidAzureTargetUri(targetUri) &&
    !isAzureSpeechEndpoint(targetUri);
  // A Target URI that names a deployment sends every model to it, so listing
  // the resource's other deployments does not apply.
  const namesOneDeployment =
    isValidEndpoint && !!parseAzureTargetUri(targetUri).deploymentName;
  const canFetch = !!apiKey && isValidEndpoint && !namesOneDeployment;
  // The model names the deployments listing classifies as image generation.
  const { data: imageCatalog } = useSWR<ImageGenerationProviderModel[]>(
    SWR_KEYS.imageGenCatalog(LLMProviderName.AZURE),
    errorHandlingFetcher
  );

  const handleFetchModels = async (signal: AbortSignal) => {
    const { models, error } = await fetchAzureModels({
      api_base: new URL(targetUri).origin,
      api_key: apiKey,
      provider_id: existingLlmProvider?.id ?? undefined,
      signal,
    });
    if (error) {
      throw new Error(error);
    }
    return models;
  };

  return (
    <ModelSelectionField
      shouldShowAutoUpdateToggle={false}
      emptyMessage={
        namesOneDeployment
          ? t("models.empty.addDescription")
          : t("azure.models.emptyNeedsCredentials")
      }
      description={
        namesOneDeployment ? t("azure.models.singleDeployment") : undefined
      }
      onRefetch={canFetch ? handleFetchModels : undefined}
      onAddModel={(modelName) => {
        // A typed image model is an opt-in image row, as a fetched image
        // deployment is. Without the catalog (loading or failed), a typed
        // name is a chat model.
        if (imageCatalog?.some((model) => model.name === modelName)) {
          const candidates = formikProps.values.image_model_candidates ?? [];
          if (candidates.some((c) => c.name === modelName)) return;
          formikProps.setFieldValue("image_model_candidates", [
            ...candidates,
            // The name is the model, so it names no other model behind it.
            { name: modelName, base_model: null },
          ]);
          return;
        }
        const current = formikProps.values.model_configurations;
        if (current.some((m) => m.name === modelName)) return;
        const updated = [
          ...current,
          {
            name: modelName,
            is_enabled: true,
            max_input_tokens: null,
            supports_image_input: false,
            supports_reasoning: false,
          },
        ];
        formikProps.setFieldValue("model_configurations", updated);
        if (!formikProps.values.test_model_name) {
          formikProps.setFieldValue("test_model_name", modelName);
        }
      }}
    />
  );
}

const processValues = (
  values: AzureModalValues,
  t: LlmModalsTranslator
): AzureModalValues => {
  let processedValues = { ...values };
  if (values.target_uri) {
    try {
      const { url, apiVersion, deploymentName } = parseAzureTargetUri(
        values.target_uri
      );
      processedValues = {
        ...processedValues,
        api_base: url.origin,
        api_version: apiVersion,
        deployment_name: deploymentName || null,
        deployment_serves_images:
          !!deploymentName && processedValues.deployment_serves_images,
      };
    } catch {
      toast.warning(t("azure.toasts.endpointParseFailed"));
    }
  }
  return processedValues;
};

export default function AzureModal({
  variant = "llm-configuration",
  existingLlmProvider,
  shouldMarkAsDefault,
  onOpenChange,
  onSuccess,
  analyticsSource,
}: LLMProviderFormProps) {
  const t = useTranslations("admin.languageModels.modals");
  const tPlaceholders = useTranslations("common.placeholders");
  const isOnboarding = variant === "onboarding";
  const { mutate } = useSWRConfig();

  const onClose = () => onOpenChange?.(false);

  const initialValues: AzureModalValues = {
    ...useInitialValues(
      isOnboarding,
      LLMProviderName.AZURE,
      existingLlmProvider
    ),
    target_uri: buildTargetUri(existingLlmProvider),
    deployment_serves_images:
      existingLlmProvider?.deployment_serves_images ?? false,
  } as AzureModalValues;

  const validationSchema = buildValidationSchema(t, isOnboarding, {
    apiKey: true,
    extra: {
      target_uri: Yup.string()
        .required(t("azure.validation.endpointRequired"))
        .test(
          "valid-target-uri",
          t("azure.validation.endpointInvalid"),
          (value) => (value ? isValidAzureTargetUri(value) : false)
        )
        .test(
          "not-speech-endpoint",
          t("azure.validation.speechEndpoint"),
          (value) => !value || !isAzureSpeechEndpoint(value)
        ),
    },
  });

  return (
    <ModalWrapper
      providerName={LLMProviderName.AZURE}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        const processedValues = processValues(values, t);

        await submitProvider({
          t,
          analyticsSource:
            analyticsSource ??
            (isOnboarding
              ? LLMProviderConfiguredSource.CHAT_ONBOARDING
              : LLMProviderConfiguredSource.ADMIN_PAGE),
          providerName: LLMProviderName.AZURE,
          values: processedValues,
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
      <TargetUriField
        title={t("azure.endpointField.title")}
        subDescription={t("azure.endpointField.description")}
        placeholder={tPlaceholders("azure.endpoint")}
      />

      <ImageDeploymentField />

      <APIKeyField providerName="Azure" />

      {!isOnboarding && (
        <>
          <InputDivider />
          <DisplayNameField />
        </>
      )}

      <InputDivider />
      <AzureModelSelection existingLlmProvider={existingLlmProvider} />

      {!isOnboarding && (
        <>
          <InputDivider />
          <ModelAccessField />
        </>
      )}
    </ModalWrapper>
  );
}
