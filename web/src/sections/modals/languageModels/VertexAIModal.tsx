"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { useFormikContext } from "formik";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import { InputSingleUploadField, InputSingleSelectField } from "@opal/form";
import { Card, MessageCard } from "@opal/components";
import {
  InputDivider,
  InputPadder,
  InputVertical,
  toast,
  Section,
} from "@opal/layouts";
import {
  LLMProviderFormProps,
  LLMProviderName,
  LLMProviderView,
} from "@/lib/languageModels/types";
import * as Yup from "yup";
import {
  useInitialValues,
  buildValidationSchema,
  BaseLLMFormValues,
} from "@/sections/modals/languageModels/utils";
import { submitProvider } from "@/sections/modals/languageModels/svc";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  ModelSelectionField,
  DisplayNameField,
  ModelAccessField,
  ModalWrapper,
} from "@/sections/modals/languageModels/shared";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { useSettings } from "@/lib/settings/hooks";

const VERTEXAI_DEFAULT_LOCATION = "global";

const AUTH_METHOD_SERVICE_ACCOUNT = "service_account_json";
const AUTH_METHOD_WORKLOAD_IDENTITY = "workload_identity";

const FIELD_VERTEX_AUTH_METHOD = "custom_config.vertex_auth_method";
const FIELD_VERTEX_CREDENTIALS = "custom_config.vertex_credentials";
const FIELD_VERTEX_LOCATION = "custom_config.vertex_location";
const FIELD_VERTEX_PROJECT = "custom_config.vertex_project";

interface VertexAIModalValues extends BaseLLMFormValues {
  custom_config: {
    vertex_auth_method: string;
    vertex_credentials: string;
    vertex_location: string;
    vertex_project: string;
  };
}

/** Blanks the field the auth method does not use. */
function withAuthMethodFields(
  config: VertexAIModalValues["custom_config"]
): VertexAIModalValues["custom_config"] {
  if (config.vertex_auth_method === AUTH_METHOD_WORKLOAD_IDENTITY) {
    return { ...config, vertex_credentials: "" };
  }
  if (config.vertex_auth_method === AUTH_METHOD_SERVICE_ACCOUNT) {
    return { ...config, vertex_project: "" };
  }
  return config;
}

interface VertexAIModalInternalsProps {
  existingLlmProvider: LLMProviderView | undefined;
  isOnboarding: boolean;
}

function VertexAIModalInternals({
  existingLlmProvider,
  isOnboarding,
}: VertexAIModalInternalsProps) {
  const t = useTranslations("admin.languageModels.modals");
  const tPlaceholders = useTranslations("common.placeholders");
  const tInputSelect = useTranslations("common.inputSelect");
  const formikProps = useFormikContext<VertexAIModalValues>();
  const authMethod = formikProps.values.custom_config?.vertex_auth_method;
  const settings = useSettings();
  const isMultiTenant = !settings.hooks_enabled;

  const showAuthMethodSelector = !isMultiTenant;

  return (
    <>
      <InputPadder>
        <Section gap={4}>
          {showAuthMethodSelector && (
            <InputVertical
              withLabel={FIELD_VERTEX_AUTH_METHOD}
              title={t("vertexAi.authMethodField.title")}
              subDescription={t("vertexAi.authMethodField.description", {
                appName: settings.appName,
              })}
            >
              <InputSingleSelectField
                name={FIELD_VERTEX_AUTH_METHOD}
                defaultOption={AUTH_METHOD_SERVICE_ACCOUNT}
                onValueChange={(value) =>
                  void formikProps.setFieldValue(
                    "custom_config",
                    withAuthMethodFields({
                      ...formikProps.values.custom_config,
                      vertex_auth_method: value,
                    })
                  )
                }
                placeholder={tInputSelect("placeholder.fallback")}
                options={[
                  {
                    value: AUTH_METHOD_SERVICE_ACCOUNT,
                    title: t("vertexAi.authMethodField.serviceAccount.label"),
                    description: t(
                      "vertexAi.authMethodField.serviceAccount.description"
                    ),
                  },
                  {
                    value: AUTH_METHOD_WORKLOAD_IDENTITY,
                    title: t("vertexAi.authMethodField.workloadIdentity.label"),
                    description: t(
                      "vertexAi.authMethodField.workloadIdentity.description"
                    ),
                  },
                ]}
              />
            </InputVertical>
          )}

          <InputVertical
            withLabel={FIELD_VERTEX_LOCATION}
            title={t("vertexAi.locationField.title")}
            subDescription={t("vertexAi.locationField.description")}
          >
            <InputTypeInField
              name={FIELD_VERTEX_LOCATION}
              placeholder={VERTEXAI_DEFAULT_LOCATION}
            />
          </InputVertical>
        </Section>
      </InputPadder>

      {authMethod === AUTH_METHOD_SERVICE_ACCOUNT && (
        <InputPadder>
          <InputVertical
            withLabel={FIELD_VERTEX_CREDENTIALS}
            title={t("vertexAi.credentialsField.title")}
            subDescription={t("vertexAi.credentialsField.description")}
          >
            <InputSingleUploadField
              name={FIELD_VERTEX_CREDENTIALS}
              accept="application/json,.json"
            />
          </InputVertical>
        </InputPadder>
      )}

      {authMethod === AUTH_METHOD_WORKLOAD_IDENTITY && (
        <>
          <InputPadder>
            <MessageCard
              outerPadding={1}
              innerPadding={1}
              variant="info"
              title={t("vertexAi.workloadIdentityNotice.title", {
                appName: settings.appName,
              })}
            />
          </InputPadder>
          <Card color="background-tint-00" border="none" padding={2}>
            <InputVertical
              withLabel={FIELD_VERTEX_PROJECT}
              title={t("vertexAi.projectField.title")}
              subDescription={t("vertexAi.projectField.description")}
            >
              <InputTypeInField
                name={FIELD_VERTEX_PROJECT}
                placeholder={tPlaceholders("vertexAi.projectId")}
              />
            </InputVertical>
          </Card>
        </>
      )}

      {!isOnboarding && (
        <>
          <InputDivider />
          <DisplayNameField disabled={!!existingLlmProvider} />
        </>
      )}

      <InputDivider />
      <ModelSelectionField shouldShowAutoUpdateToggle={true} />

      {!isOnboarding && (
        <>
          <InputDivider />
          <ModelAccessField />
        </>
      )}
    </>
  );
}

export default function VertexAIModal({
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

  const initialValues: VertexAIModalValues = {
    ...useInitialValues(
      isOnboarding,
      LLMProviderName.VERTEX_AI,
      existingLlmProvider
    ),
    custom_config: {
      vertex_auth_method:
        (existingLlmProvider?.custom_config?.vertex_auth_method as string) ??
        AUTH_METHOD_SERVICE_ACCOUNT,
      vertex_credentials:
        (existingLlmProvider?.custom_config?.vertex_credentials as string) ??
        "",
      vertex_location:
        (existingLlmProvider?.custom_config?.vertex_location as string) ??
        VERTEXAI_DEFAULT_LOCATION,
      vertex_project:
        (existingLlmProvider?.custom_config?.vertex_project as string) ?? "",
    },
  };

  const validationSchema = buildValidationSchema(t, isOnboarding, {
    extra: {
      custom_config: Yup.object({
        vertex_auth_method: Yup.string().required(
          t("vertexAi.validation.authMethodRequired")
        ),
        vertex_location: Yup.string(),
        vertex_credentials: Yup.string().when("vertex_auth_method", {
          is: AUTH_METHOD_SERVICE_ACCOUNT,
          then: (schema) =>
            schema.required(t("vertexAi.validation.credentialsRequired")),
          otherwise: (schema) => schema.notRequired(),
        }),
        vertex_project: Yup.string().when("vertex_auth_method", {
          is: AUTH_METHOD_WORKLOAD_IDENTITY,
          then: (schema) =>
            schema.required(t("vertexAi.validation.projectRequired")),
          otherwise: (schema) => schema.notRequired(),
        }),
      }),
    },
  });

  return (
    <ModalWrapper
      providerName={LLMProviderName.VERTEX_AI}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        const filteredCustomConfig = Object.fromEntries(
          Object.entries(withAuthMethodFields(values.custom_config)).filter(
            ([key, v]) => key === "vertex_auth_method" || v !== ""
          )
        );

        const submitValues = {
          ...values,
          custom_config:
            Object.keys(filteredCustomConfig).length > 0
              ? filteredCustomConfig
              : undefined,
        };

        await submitProvider({
          t,
          analyticsSource:
            analyticsSource ??
            (isOnboarding
              ? LLMProviderConfiguredSource.CHAT_ONBOARDING
              : LLMProviderConfiguredSource.ADMIN_PAGE),
          providerName: LLMProviderName.VERTEX_AI,
          values: submitValues,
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
              toast.success(
                existingLlmProvider
                  ? t("toasts.providerUpdated")
                  : t("toasts.providerEnabled")
              );
            }
          },
        });
      }}
    >
      <VertexAIModalInternals
        existingLlmProvider={existingLlmProvider}
        isOnboarding={isOnboarding}
      />
    </ModalWrapper>
  );
}
