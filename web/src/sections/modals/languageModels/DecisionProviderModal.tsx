"use client";

import { useMemo, useState } from "react";
import { Form, Formik, useFormikContext } from "formik";
import { useTranslations } from "next-intl";
import * as Yup from "yup";
import { markdown } from "@opal/utils";
import { Button, Modal } from "@opal/components";
import { InputDivider, Section, toast } from "@opal/layouts";
import { useWellKnownLLMProvider } from "@/lib/languageModels/hooks";
import {
  fetchOpenRouterModels,
  fetchTypeSafeModels,
  fetchVercelAIGatewayModels,
} from "@/lib/languageModels/svc";
import { getProvider } from "@/lib/languageModels/utils";
import { useCapabilityBadge } from "@/lib/languageModels/capabilities";
import {
  ModelsCard,
  SelectableModelRow,
} from "@/lib/languageModels/components";
import type { ErrorResponseBody } from "@/lib/fetcher";
import type {
  LLMProviderView,
  ModelConfiguration,
} from "@/lib/languageModels/types";
import {
  APIBaseField,
  APIKeyField,
  matchesModelQuery,
  DisplayNameField,
  RefetchButton,
} from "@/sections/modals/languageModels/shared";
import { APISecretField } from "@/sections/modals/languageModels/voice";

interface DecisionProviderValues {
  name: string;
  api_key: string;
  /** Zoom's second credential; the stored one shows as a placeholder. */
  api_secret: string;
  api_base: string;
  selected_model_names: string[];
}

/** The default API base of a type whose decision API takes one. */
function defaultApiBase(providerName: string): string | undefined {
  switch (providerName) {
    case "openrouter":
      return "https://openrouter.ai/api/v1";
    case "vercel_ai_gateway":
      return "https://ai-gateway.vercel.sh/v1";
    default:
      return undefined;
  }
}

interface DecisionProviderModalProps {
  providerName: string;
  existingLlmProvider?: LLMProviderView;
  onOpenChange?: (open: boolean) => void;
  onSuccess?: () => void | Promise<void>;
}

interface DecisionProviderConnection {
  id?: number;
  provider: string;
  api_key?: string;
  api_key_changed: boolean;
  api_secret?: string;
  api_secret_changed: boolean;
  api_base?: string;
}

type DecisionProviderRequest = DecisionProviderConnection &
  ({ name: string | null; selected_model_names: string[] } | { model: string });

async function requestDecisionProvider(
  path: string,
  method: string,
  body: DecisionProviderRequest
) {
  const response = await fetch(`/api/admin/llm/decision-provider${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error: ErrorResponseBody = await response.json().catch(() => ({}));
    throw new Error(error.detail || error.message || response.statusText);
  }
}

function DecisionProviderFields({
  providerName,
  existingLlmProvider,
  models,
  setFetchedModels,
  onClose,
}: DecisionProviderModalProps & {
  models: ModelConfiguration[];
  setFetchedModels: (models: ModelConfiguration[]) => void;
  onClose: () => void;
}) {
  const t = useTranslations("admin.languageModels.modals");
  const tDecision = useTranslations("admin.decisionModels");
  const [query, setQuery] = useState("");
  const shownModels = models.filter((model) =>
    matchesModelQuery(query, model.name, model.effectiveDisplayName)
  );
  // A decision row's models serve only decisions.
  const decisionBadge = useCapabilityBadge("decision");
  const { values, setFieldValue, isSubmitting, dirty, isValid } =
    useFormikContext<DecisionProviderValues>();
  const { companyName, productName, icon, voice } = getProvider(providerName);
  const hasApiBase = defaultApiBase(providerName) !== undefined;
  const selectedNames = new Set(values.selected_model_names);
  const allSelected =
    models.length > 0 && models.every((model) => selectedNames.has(model.name));

  async function refreshModels(signal: AbortSignal) {
    const params = {
      api_key:
        existingLlmProvider && values.api_key === existingLlmProvider.api_key
          ? undefined
          : values.api_key,
      provider_id: existingLlmProvider?.id,
      signal,
    };
    if (providerName === "typesafe") {
      setFetchedModels(await fetchTypeSafeModels(params));
    } else {
      const fetchModels =
        providerName === "vercel_ai_gateway"
          ? fetchVercelAIGatewayModels
          : fetchOpenRouterModels;
      const result = await fetchModels({
        ...params,
        api_key: values.api_key,
        api_base: values.api_base,
      });
      if (result.error) throw new Error(result.error);
      setFetchedModels(result.models);
    }
  }

  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="lg" height="lg">
        <Form className="h-full min-h-0 flex flex-col">
          <Modal.Header
            icon={icon}
            title={
              existingLlmProvider
                ? markdown(
                    t("setup.title.configure", {
                      provider: existingLlmProvider.name ?? productName,
                    })
                  )
                : t("setup.title.create", { product: productName })
            }
            description={tDecision("providers.description")}
            onClose={onClose}
          />
          <Modal.Body padding={2} gap={0}>
            {hasApiBase && <APIBaseField />}
            <APIKeyField providerName={companyName} />
            {providerName === "zoom_ai" && voice && (
              <APISecretField entry={voice} companyName={companyName} />
            )}
            <InputDivider />
            <DisplayNameField />
            <InputDivider />
            <ModelsCard
              title={t("models.field.title")}
              description={t("models.field.description")}
              actions={
                <Section flexDirection="row" gap={0} width="fit">
                  <Button
                    prominence="tertiary"
                    size="md"
                    disabled={!models.length || isSubmitting}
                    onClick={() =>
                      setFieldValue(
                        "selected_model_names",
                        allSelected ? [] : models.map((model) => model.name)
                      )
                    }
                  >
                    {t(
                      allSelected
                        ? "models.deselectAllButton.label"
                        : "models.selectAllButton.label"
                    )}
                  </Button>
                  {(providerName === "typesafe" ||
                    providerName === "openrouter" ||
                    providerName === "vercel_ai_gateway") &&
                    (values.api_key || existingLlmProvider) && (
                      <RefetchButton onRefetch={refreshModels} />
                    )}
                </Section>
              }
              query={query}
              onQueryChange={setQuery}
              hasModels={models.length > 0}
              hasMatches={shownModels.length > 0}
            >
              <Section gap={1} alignItems="stretch" height="auto">
                {shownModels.map((model) => {
                  const title = model.effectiveDisplayName || model.name;
                  return (
                    <SelectableModelRow
                      key={model.name}
                      checked={selectedNames.has(model.name)}
                      onCheckedChange={(checked) =>
                        setFieldValue(
                          "selected_model_names",
                          checked
                            ? [...values.selected_model_names, model.name]
                            : values.selected_model_names.filter(
                                (name) => name !== model.name
                              )
                        )
                      }
                      title={title}
                      description={
                        title === model.name ? undefined : model.name
                      }
                      tags={[decisionBadge]}
                      hoverGroup="decision-model-row"
                      modelName={model.name}
                    />
                  );
                })}
              </Section>
            </ModelsCard>
          </Modal.Body>
          <Modal.Footer>
            <Button prominence="secondary" onClick={onClose}>
              {t("setup.cancelButton.label")}
            </Button>
            <Button type="submit" disabled={isSubmitting || !dirty || !isValid}>
              {t(
                existingLlmProvider
                  ? "setup.updateButton.label"
                  : "setup.connectButton.label"
              )}
            </Button>
          </Modal.Footer>
        </Form>
      </Modal.Content>
    </Modal>
  );
}

export default function DecisionProviderModal(
  props: DecisionProviderModalProps
) {
  const { providerName, existingLlmProvider, onOpenChange, onSuccess } = props;
  const t = useTranslations("admin.languageModels.modals");
  const tVoice = useTranslations("admin.voice");
  const { wellKnownLLMProvider } = useWellKnownLLMProvider(providerName);
  const [fetchedModels, setFetchedModels] = useState<ModelConfiguration[]>([]);
  const models = useMemo(() => {
    const byName = new Map<string, ModelConfiguration>();
    for (const model of [
      ...(existingLlmProvider?.model_configurations ?? []),
      ...(wellKnownLLMProvider?.known_models ?? []),
      ...fetchedModels,
    ]) {
      if (model.supports_decisions) byName.set(model.name, model);
    }
    return [...byName.values()];
  }, [existingLlmProvider, wellKnownLLMProvider, fetchedModels]);
  const isZoom = providerName === "zoom_ai";
  const hasApiBase = defaultApiBase(providerName) !== undefined;
  const initialValues: DecisionProviderValues = {
    name: existingLlmProvider?.name ?? "",
    api_key: existingLlmProvider?.api_key ?? "",
    api_secret: existingLlmProvider?.api_secret ?? "",
    api_base:
      existingLlmProvider?.api_base ?? defaultApiBase(providerName) ?? "",
    selected_model_names:
      existingLlmProvider?.model_configurations
        .filter((model) => model.supports_decisions)
        .map((model) => model.name) ?? [],
  };
  const onClose = () => onOpenChange?.(false);

  return (
    <Formik
      initialValues={initialValues}
      validationSchema={Yup.object({
        api_key: Yup.string().required(t("validation.apiKeyRequired")),
        ...(!existingLlmProvider && {
          selected_model_names: Yup.array().min(
            1,
            t("validation.modelNameRequired")
          ),
        }),
        ...(hasApiBase && {
          api_base: Yup.string().required(t("validation.apiBaseRequired")),
        }),
        ...(isZoom &&
          !existingLlmProvider && {
            api_secret: Yup.string().required(
              tVoice("setupModal.apiSecret.required")
            ),
          }),
      })}
      validateOnMount
      onSubmit={async (values) => {
        const apiSecretChanged =
          !existingLlmProvider ||
          values.api_secret !== initialValues.api_secret;
        const connection: DecisionProviderConnection = {
          id: existingLlmProvider?.id,
          provider: providerName,
          api_key:
            values.api_key !== initialValues.api_key || !existingLlmProvider
              ? values.api_key
              : undefined,
          api_key_changed:
            !existingLlmProvider || values.api_key !== initialValues.api_key,
          ...(isZoom && apiSecretChanged
            ? { api_secret: values.api_secret, api_secret_changed: true }
            : { api_secret_changed: false }),
          api_base: values.api_base || undefined,
        };
        try {
          if (
            !existingLlmProvider ||
            connection.api_key_changed ||
            connection.api_secret_changed ||
            values.api_base !== initialValues.api_base
          ) {
            const testModel = values.selected_model_names[0] ?? models[0]?.name;
            if (testModel)
              await requestDecisionProvider("/test", "POST", {
                ...connection,
                model: testModel,
              });
          }
          await requestDecisionProvider("", "PUT", {
            ...connection,
            name: values.name || null,
            selected_model_names: values.selected_model_names,
          });
          await onSuccess?.();
          onClose();
        } catch (error) {
          toast.error(
            error instanceof Error
              ? error.message
              : t("toasts.testProviderFailed")
          );
        }
      }}
    >
      <DecisionProviderFields
        {...props}
        models={models}
        setFetchedModels={setFetchedModels}
        onClose={onClose}
      />
    </Formik>
  );
}
