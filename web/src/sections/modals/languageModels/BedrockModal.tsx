"use client";

import { useTranslations } from "next-intl";
import { useSettings } from "@/lib/settings/hooks";
import { useSWRConfig } from "swr";
import { useFormikContext } from "formik";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import { InputSingleSelectField } from "@opal/form";
import PasswordInputTypeInField from "@/refresh-components/form/PasswordInputTypeInField";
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
  withFetchedModels,
} from "@/sections/modals/languageModels/utils";
import { submitProvider } from "@/sections/modals/languageModels/svc";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  ModelSelectionField,
  DisplayNameField,
  ModelAccessField,
  ModalWrapper,
} from "@/sections/modals/languageModels/shared";
import { fetchBedrockModels } from "@/lib/languageModels/svc";
import { Card, MessageCard } from "@opal/components";
import {
  InputDivider,
  InputPadder,
  InputVertical,
  toast,
  Section,
} from "@opal/layouts";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";

const AWS_REGION_OPTIONS = [
  { name: "us-east-1", value: "us-east-1" },
  { name: "us-east-2", value: "us-east-2" },
  { name: "us-west-2", value: "us-west-2" },
  { name: "us-gov-east-1", value: "us-gov-east-1" },
  { name: "us-gov-west-1", value: "us-gov-west-1" },
  { name: "ap-northeast-1", value: "ap-northeast-1" },
  { name: "ap-south-1", value: "ap-south-1" },
  { name: "ap-southeast-1", value: "ap-southeast-1" },
  { name: "ap-southeast-2", value: "ap-southeast-2" },
  { name: "ap-east-1", value: "ap-east-1" },
  { name: "ca-central-1", value: "ca-central-1" },
  { name: "eu-central-1", value: "eu-central-1" },
  { name: "eu-west-2", value: "eu-west-2" },
];
const AUTH_METHOD_IAM = "iam";
const AUTH_METHOD_ACCESS_KEY = "access_key";
const AUTH_METHOD_LONG_TERM_API_KEY = "long_term_api_key";
const FIELD_AWS_REGION_NAME = "custom_config.AWS_REGION_NAME";
const FIELD_BEDROCK_AUTH_METHOD = "custom_config.BEDROCK_AUTH_METHOD";
const FIELD_AWS_ACCESS_KEY_ID = "custom_config.AWS_ACCESS_KEY_ID";
const FIELD_AWS_SECRET_ACCESS_KEY = "custom_config.AWS_SECRET_ACCESS_KEY";
const FIELD_AWS_BEARER_TOKEN_BEDROCK = "custom_config.AWS_BEARER_TOKEN_BEDROCK";
const FIELD_AWS_ROLE_NAME = "custom_config.AWS_ROLE_NAME";
const FIELD_AWS_EXTERNAL_ID = "custom_config.AWS_EXTERNAL_ID";

interface BedrockModalValues extends BaseLLMFormValues {
  custom_config: {
    AWS_REGION_NAME: string;
    BEDROCK_AUTH_METHOD?: string;
    AWS_ACCESS_KEY_ID?: string;
    AWS_SECRET_ACCESS_KEY?: string;
    AWS_BEARER_TOKEN_BEDROCK?: string;
    AWS_ROLE_NAME?: string;
    AWS_EXTERNAL_ID?: string;
  };
}

/** Blanks the credential fields the auth method does not use. */
function withAuthMethodFields(
  config: BedrockModalValues["custom_config"]
): BedrockModalValues["custom_config"] {
  switch (config.BEDROCK_AUTH_METHOD) {
    case AUTH_METHOD_IAM:
      return {
        ...config,
        AWS_ACCESS_KEY_ID: "",
        AWS_SECRET_ACCESS_KEY: "",
        AWS_BEARER_TOKEN_BEDROCK: "",
      };
    case AUTH_METHOD_ACCESS_KEY:
      return { ...config, AWS_BEARER_TOKEN_BEDROCK: "" };
    case AUTH_METHOD_LONG_TERM_API_KEY:
      // A bearer token is bound to one account, so it cannot assume a role.
      return {
        ...config,
        AWS_ACCESS_KEY_ID: "",
        AWS_SECRET_ACCESS_KEY: "",
        AWS_ROLE_NAME: "",
        AWS_EXTERNAL_ID: "",
      };
    default:
      return config;
  }
}

interface BedrockModalInternalsProps {
  existingLlmProvider: LLMProviderView | undefined;
  isOnboarding: boolean;
}

function BedrockModalInternals({
  existingLlmProvider,
  isOnboarding,
}: BedrockModalInternalsProps) {
  const t = useTranslations("admin.languageModels.modals");
  const tInputSelect = useTranslations("common.inputSelect");
  const { appName } = useSettings();
  const formikProps = useFormikContext<BedrockModalValues>();
  const authMethod = formikProps.values.custom_config?.BEDROCK_AUTH_METHOD;
  // On edit, the initial secrets are the backend's masked stored values.
  const storedConfig = formikProps.initialValues.custom_config;
  // A provider saved with a region outside the list (a newer AWS region)
  // keeps it as an option, so the saved value shows instead of an error.
  const savedRegion = formikProps.values.custom_config?.AWS_REGION_NAME;
  const regionOptions = AWS_REGION_OPTIONS.map((option) => ({
    value: option.value,
    title: option.name,
  }));
  if (savedRegion && !AWS_REGION_OPTIONS.some((o) => o.value === savedRegion)) {
    regionOptions.push({ value: savedRegion, title: savedRegion });
  }

  const isAuthComplete =
    authMethod === AUTH_METHOD_IAM ||
    (authMethod === AUTH_METHOD_ACCESS_KEY &&
      formikProps.values.custom_config?.AWS_ACCESS_KEY_ID &&
      formikProps.values.custom_config?.AWS_SECRET_ACCESS_KEY) ||
    (authMethod === AUTH_METHOD_LONG_TERM_API_KEY &&
      formikProps.values.custom_config?.AWS_BEARER_TOKEN_BEDROCK);

  const isFetchDisabled =
    !formikProps.values.custom_config?.AWS_REGION_NAME || !isAuthComplete;

  const handleFetchModels = async () => {
    const { models, error } = await fetchBedrockModels({
      aws_region_name: formikProps.values.custom_config?.AWS_REGION_NAME ?? "",
      aws_access_key_id: formikProps.values.custom_config?.AWS_ACCESS_KEY_ID,
      aws_secret_access_key:
        formikProps.values.custom_config?.AWS_SECRET_ACCESS_KEY,
      aws_bearer_token_bedrock:
        formikProps.values.custom_config?.AWS_BEARER_TOKEN_BEDROCK,
      aws_role_name: formikProps.values.custom_config?.AWS_ROLE_NAME,
      aws_external_id: formikProps.values.custom_config?.AWS_EXTERNAL_ID,
      provider_id: existingLlmProvider?.id ?? undefined,
    });
    if (error) {
      throw new Error(error);
    }
    formikProps.setValues(withFetchedModels(models));
  };

  return (
    <>
      <InputPadder>
        <Section gap={4}>
          <InputVertical
            withLabel={FIELD_AWS_REGION_NAME}
            title={t("bedrock.regionField.title")}
            subDescription={t("bedrock.regionField.description")}
          >
            <InputSingleSelectField
              name={FIELD_AWS_REGION_NAME}
              placeholder={t("bedrock.regionField.placeholder")}
              options={regionOptions}
            />
          </InputVertical>

          <InputVertical
            withLabel={FIELD_BEDROCK_AUTH_METHOD}
            title={t("bedrock.authMethodField.title")}
            subDescription={t("bedrock.authMethodField.description", {
              appName,
            })}
          >
            <InputSingleSelectField
              name={FIELD_BEDROCK_AUTH_METHOD}
              defaultOption={AUTH_METHOD_IAM}
              onValueChange={(value) =>
                void formikProps.setFieldValue(
                  "custom_config",
                  withAuthMethodFields({
                    ...formikProps.values.custom_config,
                    BEDROCK_AUTH_METHOD: value,
                  })
                )
              }
              placeholder={tInputSelect("placeholder.fallback")}
              options={[
                {
                  value: AUTH_METHOD_IAM,
                  title: t("bedrock.authMethodField.iam.label"),
                  description: t("bedrock.authMethodField.iam.description"),
                },
                {
                  value: AUTH_METHOD_ACCESS_KEY,
                  title: t("bedrock.authMethodField.accessKey.label"),
                  description: t(
                    "bedrock.authMethodField.accessKey.description"
                  ),
                },
                {
                  value: AUTH_METHOD_LONG_TERM_API_KEY,
                  title: t("bedrock.authMethodField.longTermApiKey.label"),
                  description: t(
                    "bedrock.authMethodField.longTermApiKey.description"
                  ),
                },
              ]}
            />
          </InputVertical>
        </Section>
      </InputPadder>

      {authMethod === AUTH_METHOD_ACCESS_KEY && (
        <Card color="background-tint-00" border="none" padding={2}>
          <Section gap={4}>
            <InputVertical
              withLabel={FIELD_AWS_ACCESS_KEY_ID}
              title={t("bedrock.accessKeyIdField.title")}
            >
              <InputTypeInField
                name={FIELD_AWS_ACCESS_KEY_ID}
                // oxlint-disable-next-line i18n/no-raw-jsx-text -- AWS example key, not copy
                placeholder="AKIAIOSFODNN7EXAMPLE"
              />
            </InputVertical>
            <InputVertical
              withLabel={FIELD_AWS_SECRET_ACCESS_KEY}
              title={t("bedrock.secretAccessKeyField.title")}
            >
              <PasswordInputTypeInField
                name={FIELD_AWS_SECRET_ACCESS_KEY}
                placeholder="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
                existingValue={storedConfig?.AWS_SECRET_ACCESS_KEY || undefined}
              />
            </InputVertical>
          </Section>
        </Card>
      )}

      {authMethod === AUTH_METHOD_IAM && (
        <InputPadder>
          <MessageCard
            outerPadding={1}
            innerPadding={1}
            variant="info"
            title={t("bedrock.iamNotice.title", { appName })}
          />
        </InputPadder>
      )}

      {(authMethod === AUTH_METHOD_IAM ||
        authMethod === AUTH_METHOD_ACCESS_KEY) && (
        <Card color="background-tint-00" border="none" padding={2}>
          <Section gap={4}>
            <InputVertical
              withLabel={FIELD_AWS_ROLE_NAME}
              title={t("bedrock.assumeRoleField.title")}
              subDescription={t("bedrock.assumeRoleField.description", {
                appName,
              })}
              suffix="optional"
            >
              <InputTypeInField
                name={FIELD_AWS_ROLE_NAME}
                placeholder="arn:aws:iam::123456789012:role/bedrock-access"
              />
            </InputVertical>
            <InputVertical
              withLabel={FIELD_AWS_EXTERNAL_ID}
              title={t("bedrock.externalIdField.title")}
              subDescription={t("bedrock.externalIdField.description")}
              suffix="optional"
            >
              <InputTypeInField name={FIELD_AWS_EXTERNAL_ID} />
            </InputVertical>
          </Section>
        </Card>
      )}

      {authMethod === AUTH_METHOD_LONG_TERM_API_KEY && (
        <Card color="background-tint-00" border="none" padding={2}>
          <Section gap={2}>
            <InputVertical
              withLabel={FIELD_AWS_BEARER_TOKEN_BEDROCK}
              title={t("bedrock.longTermApiKeyField.title")}
            >
              <PasswordInputTypeInField
                name={FIELD_AWS_BEARER_TOKEN_BEDROCK}
                placeholder={t("bedrock.longTermApiKeyField.placeholder")}
                existingValue={
                  storedConfig?.AWS_BEARER_TOKEN_BEDROCK || undefined
                }
              />
            </InputVertical>
          </Section>
        </Card>
      )}

      {!isOnboarding && (
        <>
          <InputDivider />
          <DisplayNameField />
        </>
      )}

      <InputDivider />
      <ModelSelectionField
        shouldShowAutoUpdateToggle={false}
        onRefetch={isFetchDisabled ? undefined : handleFetchModels}
      />

      {!isOnboarding && (
        <>
          <InputDivider />
          <ModelAccessField />
        </>
      )}
    </>
  );
}

export default function BedrockModal({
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

  const initialValues: BedrockModalValues = {
    ...useInitialValues(
      isOnboarding,
      LLMProviderName.BEDROCK,
      existingLlmProvider
    ),
    custom_config: {
      AWS_REGION_NAME:
        (existingLlmProvider?.custom_config?.AWS_REGION_NAME as string) ?? "",
      BEDROCK_AUTH_METHOD:
        (existingLlmProvider?.custom_config?.BEDROCK_AUTH_METHOD as string) ??
        AUTH_METHOD_ACCESS_KEY,
      AWS_ACCESS_KEY_ID:
        (existingLlmProvider?.custom_config?.AWS_ACCESS_KEY_ID as string) ?? "",
      AWS_SECRET_ACCESS_KEY:
        (existingLlmProvider?.custom_config?.AWS_SECRET_ACCESS_KEY as string) ??
        "",
      AWS_BEARER_TOKEN_BEDROCK:
        (existingLlmProvider?.custom_config
          ?.AWS_BEARER_TOKEN_BEDROCK as string) ?? "",
      AWS_ROLE_NAME: existingLlmProvider?.custom_config?.AWS_ROLE_NAME ?? "",
      AWS_EXTERNAL_ID:
        existingLlmProvider?.custom_config?.AWS_EXTERNAL_ID ?? "",
    },
  };

  const validationSchema = buildValidationSchema(t, isOnboarding, {
    extra: {
      custom_config: Yup.object({
        AWS_REGION_NAME: Yup.string().required(
          t("bedrock.validation.regionRequired")
        ),
      }),
    },
  });

  return (
    <ModalWrapper
      providerName={LLMProviderName.BEDROCK}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        const filteredCustomConfig = Object.fromEntries(
          Object.entries(withAuthMethodFields(values.custom_config)).filter(
            ([, v]) => v !== ""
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
          providerName: LLMProviderName.BEDROCK,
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
      <BedrockModalInternals
        existingLlmProvider={existingLlmProvider}
        isOnboarding={isOnboarding}
      />
    </ModalWrapper>
  );
}
