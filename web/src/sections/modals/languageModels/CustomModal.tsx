"use client";

import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";
import { useSWRConfig } from "swr";
import { useFormikContext } from "formik";
import {
  LLMProviderFormProps,
  LLMProviderName,
} from "@/lib/languageModels/types";
import type { ModelConfiguration } from "@/lib/languageModels/types";
import * as Yup from "yup";
import {
  clampModelSettings,
  useInitialValues,
} from "@/sections/modals/languageModels/utils";
import { submitProvider } from "@/sections/modals/languageModels/svc";
import { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import {
  AddModelInput,
  APIKeyField,
  APIBaseField,
  DisplayNameField,
  matchesModelQuery,
  ModelAccessField,
  ModalWrapper,
  useApiBaseSubDescription,
} from "@/sections/modals/languageModels/shared";
import { ModelsCard } from "@/lib/languageModels/components";
import { Hoverable } from "@opal/core";
import { ModelSettingsPopover } from "@/sections/modals/languageModels/ModelSettingsPopover";
import {
  useCatalogModelCapabilities,
  useCustomProviderNames,
} from "@/lib/languageModels/hooks";
import { useDebouncedValue } from "@opal/hooks";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import {
  InputKeyValue as KeyValueInput,
  type KeyValue,
} from "@opal/components";
import { InputSingleComboBox } from "@opal/components";
import { InputTypeIn } from "@opal/components";
import { InputSingleSelect } from "@opal/components";
import { Button, Text } from "@opal/components";
import { SvgMinusCircle } from "@opal/icons";
import { cn, markdown } from "@opal/utils";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import {
  Content,
  InputDivider,
  InputPadder,
  InputVertical,
  toast,
  Section,
} from "@opal/layouts";

const CATALOG_LOOKUP_DEBOUNCE_MS = 300;

const MODEL_GRID_COLS =
  "grid-cols-[2fr_2fr_minmax(10rem,1fr)_1fr_2.25rem_2.25rem]";

type CustomModelConfiguration = Pick<
  ModelConfiguration,
  | "name"
  | "is_enabled"
  | "max_input_tokens"
  | "supports_image_input"
  | "supports_reasoning"
  | "supports_chat"
  | "supports_decisions"
  | "supported_reasoning_efforts"
  | "reasoning_effort_max"
  | "reasoning_effort_default"
  | "temperature_default"
> & {
  display_name: string;
};

interface ModelConfigurationItemProps {
  model: CustomModelConfiguration;
  /** Set when Onyx's model catalog knows the model: the catalog's image
   *  input value, which wins over the admin's choice. */
  catalogImageInput?: boolean;
  onChange: (next: CustomModelConfiguration) => void;
  onRemove: () => void;
  canRemove: boolean;
  /** The name or display name field gains or loses focus. */
  onEditingChange: (editing: boolean) => void;
}

function ModelConfigurationItem({
  model,
  catalogImageInput,
  onChange,
  onRemove,
  canRemove,
  onEditingChange,
}: ModelConfigurationItemProps) {
  const t = useTranslations("admin.languageModels.modals");
  // Keeps the hover-revealed settings visible while their popover, which is
  // portaled outside the row, is open.
  const [settingsOpen, setSettingsOpen] = useState(false);
  return (
    <Hoverable.Root
      group="custom-model-row"
      interaction={settingsOpen ? "hover" : "rest"}
    >
      <div className={cn("grid items-center gap-1", MODEL_GRID_COLS)}>
        <InputTypeIn
          placeholder={t("custom.modelRow.namePlaceholder")}
          value={model.name}
          onChange={(e) => onChange({ ...model, name: e.target.value })}
          onFocus={() => onEditingChange(true)}
          onBlur={() => onEditingChange(false)}
        />
        <InputTypeIn
          placeholder={t("custom.modelRow.displayNamePlaceholder")}
          value={model.display_name}
          onChange={(e) => onChange({ ...model, display_name: e.target.value })}
          onFocus={() => onEditingChange(true)}
          onBlur={() => onEditingChange(false)}
        />
        <InputSingleSelect
          value={
            (catalogImageInput ?? model.supports_image_input)
              ? "text-image"
              : "text-only"
          }
          onValueChange={(value) =>
            onChange({ ...model, supports_image_input: value === "text-image" })
          }
          disabled={catalogImageInput !== undefined}
          tooltip={
            catalogImageInput !== undefined
              ? t("custom.modelRow.inputTypeCatalog.tooltip")
              : undefined
          }
          defaultOption="text-only"
          placeholder={t("custom.modelRow.inputTypePlaceholder")}
          options={[
            { value: "text-only", title: t("custom.modelRow.textOnly.label") },
            {
              value: "text-image",
              title: t("custom.modelRow.textImage.label"),
            },
          ]}
        />
        <InputTypeIn
          placeholder={t("custom.modelRow.maxTokensPlaceholder")}
          value={model.max_input_tokens?.toString() ?? ""}
          onChange={(e) =>
            onChange({
              ...model,
              max_input_tokens:
                e.target.value === "" ? null : Number(e.target.value),
            })
          }
          type="number"
        />
        <Hoverable.Item group="custom-model-row" variant="appear-on-hover">
          <ModelSettingsPopover
            model={model}
            onChange={(patch) => onChange({ ...model, ...patch })}
            onOpenChange={setSettingsOpen}
          />
        </Hoverable.Item>
        <Button
          disabled={!canRemove}
          prominence="tertiary"
          icon={SvgMinusCircle}
          onClick={onRemove}
        />
      </div>
    </Hoverable.Root>
  );
}

/** A custom provider's models, typed in by name, in the shared Models card. */
function ModelConfigurationList() {
  const t = useTranslations("admin.languageModels.modals");
  const [query, setQuery] = useState("");
  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const formikProps = useFormikContext<{
    provider: string;
    model_configurations: CustomModelConfiguration[];
  }>();
  const models = formikProps.values.model_configurations;
  const provider = formikProps.values.provider;
  // A string, so the debounce sees an equal value between renders.
  const lookupKey = useDebouncedValue(
    JSON.stringify([provider, ...models.map((model) => model.name.trim())]),
    CATALOG_LOOKUP_DEBOUNCE_MS
  );
  const [lookupProvider = "", ...lookupNames] = JSON.parse(
    lookupKey
  ) as string[];
  const catalog = useCatalogModelCapabilities(lookupProvider, lookupNames);
  function catalogImageInput(name: string): boolean | undefined {
    // The answer is for an older provider until the debounce catches up.
    const entry =
      lookupProvider === provider ? catalog.get(name.trim()) : undefined;
    return entry?.capabilities_from_catalog
      ? (entry.supports_image_input ?? false)
      : undefined;
  }
  // Keeps each row's index, which its edits address.
  const shown = models
    .map((model, index) => ({ model, index }))
    .filter(
      ({ model, index }) =>
        index === editingIndex ||
        matchesModelQuery(query, model.name, model.display_name)
    );

  function handleChange(index: number, next: CustomModelConfiguration) {
    const updated = [...models];
    updated[index] = next;
    formikProps.setFieldValue("model_configurations", updated);
  }

  function handleRemove(index: number) {
    formikProps.setFieldValue(
      "model_configurations",
      models.filter((_, i) => i !== index)
    );
  }

  function handleAdd(name: string) {
    formikProps.setFieldValue("model_configurations", [
      // A new provider starts with one blank row; an added model replaces it.
      ...models.filter((model) => model.name.trim() !== ""),
      {
        name,
        display_name: "",
        is_enabled: true,
        max_input_tokens: null,
        supports_image_input: false,
        supports_reasoning: false,
      },
    ]);
  }

  return (
    <ModelsCard
      title={t("models.field.title")}
      description={t("models.field.description")}
      query={query}
      onQueryChange={setQuery}
      hasModels={models.length > 0}
      hasMatches={shown.length > 0}
      emptyDescription={t("models.empty.addDescription")}
      footer={
        <AddModelInput
          existingNames={models.map((model) => model.name)}
          onAdd={handleAdd}
        />
      }
    >
      <div className={cn("grid items-center gap-1", MODEL_GRID_COLS)}>
        <Text font="main-ui-action" color="text-05">
          {t("custom.modelTable.name.header")}
        </Text>
        <Text font="main-ui-action" color="text-05">
          {t("custom.modelTable.displayName.header")}
        </Text>
        <Text font="main-ui-action" color="text-05">
          {t("custom.modelTable.inputType.header")}
        </Text>
        <Text font="main-ui-action" color="text-05">
          {t("custom.modelTable.maxTokens.header")}
        </Text>
      </div>
      {shown.map(({ model, index }) => (
        <ModelConfigurationItem
          key={index}
          model={model}
          catalogImageInput={catalogImageInput(model.name)}
          onChange={(next) => handleChange(index, next)}
          onRemove={() => handleRemove(index)}
          canRemove={models.length > 1}
          onEditingChange={(editing) =>
            setEditingIndex((current) =>
              editing ? index : current === index ? null : current
            )
          }
        />
      ))}
    </ModelsCard>
  );
}

function CustomConfigKeyValue() {
  const t = useTranslations("admin.languageModels.modals");
  const formikProps = useFormikContext<{ custom_config_list: KeyValue[] }>();
  return (
    <KeyValueInput
      items={formikProps.values.custom_config_list}
      keyPlaceholder={t("custom.envVars.keyInput.placeholder")}
      onChange={(items) =>
        formikProps.setFieldValue("custom_config_list", items)
      }
      addButtonLabel={t("custom.envVars.addButton.label")}
    />
  );
}

function ProviderNameSelect({ disabled }: { disabled?: boolean }) {
  const t = useTranslations("admin.languageModels.modals");
  const { customProviderNames } = useCustomProviderNames();
  const { values, setFieldValue } = useFormikContext<{ provider: string }>();

  const options = useMemo(
    () =>
      (customProviderNames ?? []).map((opt) => ({
        value: opt.value,
        title: opt.value,
        description: opt.label,
      })),
    [customProviderNames]
  );

  return (
    <InputSingleComboBox
      mode="open"
      value={values.provider}
      onValueChange={(value) => setFieldValue("provider", value)}
      options={options}
      placeholder={t("custom.providerField.placeholder")}
      disabled={disabled}
      dropdownMaxHeight="60vh"
    />
  );
}

function keyValueListToDict(items: KeyValue[]): Record<string, string> {
  const result: Record<string, string> = {};
  for (const { key, value } of items) {
    if (key.trim() !== "") {
      result[key] = value;
    }
  }
  return result;
}

export default function CustomModal({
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
  const apiBaseSubDescription = useApiBaseSubDescription();

  const onClose = () => onOpenChange?.(false);

  const initialValues = {
    ...useInitialValues(
      isOnboarding,
      LLMProviderName.CUSTOM,
      existingLlmProvider
    ),
    provider: existingLlmProvider?.provider ?? "",
    // Custom providers must never be in auto mode: the backend's auto-mode
    // sync keys off the provider string, so a custom provider named e.g.
    // "openai" would get the recommended OpenAI models merged into it.
    is_auto_mode: false,
    api_version: existingLlmProvider?.api_version ?? "",
    model_configurations: existingLlmProvider?.model_configurations.map((mc) =>
      // Stored policy can exceed a capability that shrank since the save,
      // and the API rejects such values on submit.
      clampModelSettings({
        name: mc.name,
        display_name: mc.display_name ?? "",
        is_enabled: mc.is_enabled,
        max_input_tokens: mc.max_input_tokens ?? null,
        supports_image_input: mc.supports_image_input,
        supports_reasoning: mc.supports_reasoning,
        supports_chat: mc.supports_chat,
        supports_decisions: mc.supports_decisions,
        supported_reasoning_efforts: mc.supported_reasoning_efforts,
        reasoning_effort_max: mc.reasoning_effort_max,
        reasoning_effort_default: mc.reasoning_effort_default,
        temperature_default: mc.temperature_default,
      })
    ) ?? [
      {
        name: "",
        display_name: "",
        is_enabled: true,
        max_input_tokens: null,
        supports_image_input: false,
        supports_reasoning: false,
        supported_reasoning_efforts: undefined,
        supports_chat: undefined,
        supports_decisions: undefined,
        reasoning_effort_max: null,
        reasoning_effort_default: null,
        temperature_default: null,
      },
    ],
    custom_config_list: existingLlmProvider?.custom_config
      ? Object.entries(existingLlmProvider.custom_config).map(
          ([key, value]) => ({ key, value: String(value) })
        )
      : [],
  };

  const modelConfigurationSchema = Yup.object({
    name: Yup.string().required(t("validation.modelNameRequired")),
    max_input_tokens: Yup.number()
      .transform((value, originalValue) =>
        originalValue === "" || originalValue === undefined ? null : value
      )
      .nullable()
      .optional(),
  });

  const validationSchema = isOnboarding
    ? Yup.object().shape({
        provider: Yup.string().required(
          t("custom.validation.providerNameRequired")
        ),
        model_configurations: Yup.array(modelConfigurationSchema),
      })
    : Yup.object().shape({
        name: Yup.string().required(t("custom.validation.displayNameRequired")),
        provider: Yup.string().required(
          t("custom.validation.providerNameRequired")
        ),
        model_configurations: Yup.array(modelConfigurationSchema),
      });

  return (
    <ModalWrapper
      providerName={LLMProviderName.CUSTOM}
      llmProvider={existingLlmProvider}
      onClose={onClose}
      initialValues={initialValues}
      validationSchema={validationSchema}
      description={t("custom.description")}
      onSubmit={async (values, { setSubmitting, setStatus }) => {
        setSubmitting(true);

        const modelConfigurations = values.model_configurations
          .filter((mc) => mc.name.trim() !== "")
          .map((mc) => ({
            name: mc.name,
            // Empty shows the model's own name.
            display_name: mc.display_name || null,
            is_enabled: mc.is_enabled,
            max_input_tokens: mc.max_input_tokens ?? null,
            supports_image_input: mc.supports_image_input,
            supports_reasoning: mc.supports_reasoning,
            supports_chat: mc.supports_chat,
            supports_decisions: mc.supports_decisions,
            supported_reasoning_efforts: mc.supported_reasoning_efforts,
            reasoning_effort_max: mc.reasoning_effort_max,
            reasoning_effort_default: mc.reasoning_effort_default,
            temperature_default: mc.temperature_default,
          }));

        if (modelConfigurations.length === 0) {
          toast.error(t("custom.toasts.modelNameRequired"));
          setSubmitting(false);
          return;
        }

        // Always send custom_config as a dict (even empty) so the backend
        // preserves it as non-null — this is the signal that the provider was
        // created via CustomModal.
        const customConfig = keyValueListToDict(values.custom_config_list);

        await submitProvider({
          t,
          analyticsSource:
            analyticsSource ??
            (isOnboarding
              ? LLMProviderConfiguredSource.CHAT_ONBOARDING
              : LLMProviderConfiguredSource.ADMIN_PAGE),
          providerName: (values as Record<string, unknown>).provider as string,
          values: {
            ...values,
            model_configurations: modelConfigurations,
            custom_config: customConfig,
          },
          initialValues: {
            ...initialValues,
            custom_config: keyValueListToDict(initialValues.custom_config_list),
          },
          existingLlmProvider,
          shouldMarkAsDefault,
          isCustomProvider: true,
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
      <InputPadder>
        <InputVertical
          withLabel="provider"
          disabled={!!existingLlmProvider}
          title={t("custom.providerField.title")}
          subDescription={markdown(t("custom.providerField.description"))}
        >
          <ProviderNameSelect disabled={!!existingLlmProvider} />
        </InputVertical>
      </InputPadder>

      <APIKeyField
        optional
        subDescription={t("custom.apiKeyField.description")}
      />

      <APIBaseField optional subDescription={apiBaseSubDescription} />

      <InputPadder>
        <InputVertical
          withLabel="api_version"
          title={t("custom.apiVersionField.title")}
          suffix={t("setup.optionalSuffix.label")}
        >
          <InputTypeInField name="api_version" />
        </InputVertical>
      </InputPadder>

      <InputPadder>
        <Section gap={3}>
          <Content
            font="main-content-emphasis"
            title={t("custom.envVars.title")}
            description={markdown(t("custom.envVars.description"))}
            width="full"
          />

          <CustomConfigKeyValue />
        </Section>
      </InputPadder>

      {!isOnboarding && (
        <>
          <InputDivider />
          <DisplayNameField required />
        </>
      )}

      <InputDivider />
      <ModelConfigurationList />

      {!isOnboarding && (
        <>
          <InputDivider />
          <ModelAccessField />
        </>
      )}
    </ModalWrapper>
  );
}
