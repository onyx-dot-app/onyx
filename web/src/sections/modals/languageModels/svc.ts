import {
  LLMProviderName,
  type LLMProviderView,
  type ModelConfiguration,
} from "@/lib/languageModels/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { toast } from "@opal/layouts";
import isEqual from "lodash/isEqual";
import { parseAzureTargetUri } from "@/lib/azureTargetUri";
import {
  track,
  AnalyticsEvent,
  LLMProviderConfiguredSource,
} from "@/lib/analytics/utils";
import {
  BaseLLMFormValues,
  DefaultModelRequest,
  ImageModelCandidate,
  ImageModelChange,
  LlmModalsTranslator,
  TestApiKeyResult,
} from "@/sections/modals/languageModels/utils";

/** The staged image model changes, and each fetched image model with a
 *  saved row, as the provider save's `image_models`. A model has one
 *  `is_enabled`, so a model the chat list disables in the same save stays
 *  disabled; a staged image rename does not re-enable it. */
function imageModelsRequest(
  changes: Record<string, ImageModelChange> | undefined,
  disabledInChat: ReadonlySet<string>,
  candidates: ImageModelCandidate[] | undefined
): {
  name: string;
  is_enabled: boolean;
  display_name?: string | null;
  base_model?: string | null;
}[] {
  const names = new Set([
    ...Object.keys(changes ?? {}),
    ...(candidates ?? [])
      .filter((c) => c.is_enabled !== undefined)
      .map((c) => c.name),
  ]);
  return [...names].map((name) => {
    const change = changes?.[name];
    // A fetched or typed image deployment names the model behind it, or null
    // for none; a model the form did not find keeps its stored one.
    const candidate = candidates?.find((c) => c.name === name);
    const isEnabled = change?.isEnabled ?? candidate?.is_enabled ?? false;
    return {
      name,
      is_enabled: isEnabled && !disabledInChat.has(name),
      ...(change?.displayName !== undefined && {
        display_name: change.displayName,
      }),
      ...(candidate && { base_model: candidate.base_model }),
    };
  });
}

/** The models this save unchecks in the chat list. */
function disabledInChat(
  initial: ModelConfiguration[],
  current: ModelConfiguration[]
): Set<string> {
  const wasEnabled = new Set(
    initial.filter((m) => m.is_enabled).map((m) => m.name)
  );
  return new Set(
    current
      .filter((m) => !m.is_enabled && wasEnabled.has(m.name))
      .map((m) => m.name)
  );
}

const submitLlmTestRequest = async (
  payload: Record<string, unknown>,
  fallbackErrorMessage: string,
  url = "/api/admin/llm/test"
): Promise<TestApiKeyResult> => {
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!response.ok) {
      const errorMsg = (await response.json()).detail;
      return { ok: false, errorMessage: errorMsg };
    }

    return { ok: true };
  } catch {
    return {
      ok: false,
      errorMessage: fallbackErrorMessage,
    };
  }
};

export const testApiKeyHelper = async (
  t: LlmModalsTranslator,
  providerName: string,
  formValues: Record<string, unknown>,
  apiKey?: string,
  modelName?: string,
  customConfigOverride?: Record<string, unknown>
): Promise<TestApiKeyResult> => {
  let finalApiBase = formValues?.api_base;
  let finalApiVersion = formValues?.api_version;
  let finalDeploymentName = formValues?.deployment_name;

  if (providerName === "azure" && formValues?.target_uri) {
    try {
      const { url, apiVersion, deploymentName } = parseAzureTargetUri(
        formValues.target_uri as string
      );
      finalApiBase = url.origin;
      finalApiVersion = apiVersion;
      finalDeploymentName = deploymentName || "";
    } catch {
      // leave defaults so validation can surface errors upstream
    }
  }

  const payload = {
    api_key: apiKey ?? formValues?.api_key,
    api_base: finalApiBase,
    api_version: finalApiVersion,
    deployment_name: finalDeploymentName,
    provider: providerName,
    api_key_changed: true,
    custom_config_changed: true,
    custom_config: {
      ...(formValues?.custom_config as Record<string, unknown> | undefined),
      ...customConfigOverride,
    },
    model: modelName ?? (formValues?.test_model_name as string) ?? "",
  };

  return await submitLlmTestRequest(payload, t("toasts.testApiKeyFailed"));
};

export const testCustomProvider = async (
  t: LlmModalsTranslator,
  formValues: Record<string, unknown>
): Promise<TestApiKeyResult> => {
  return await submitLlmTestRequest(
    { ...formValues },
    t("toasts.testCustomProviderFailed")
  );
};

/** What a provider save tests and saves with, before the endpoint adds its
 *  own fields. Undefined fields are left out of the request. */
export interface ProviderConnectionRequest {
  provider: string;
  id?: number;
  name: string | null | undefined;
  api_key: string | undefined;
  api_key_changed: boolean;
  api_secret?: string;
  api_secret_changed?: boolean;
  api_base: string | undefined;
  model_configurations: ModelConfiguration[];
}

/**
 * The endpoints a provider save tests and saves through, when they are not
 * the provider endpoints chat and voice rows use (e.g. a decision row's).
 */
export interface ProviderRequests {
  /** Tests the connection with one model. */
  test: (
    connection: ProviderConnectionRequest,
    model: string,
    fallbackErrorMessage: string
  ) => Promise<TestApiKeyResult>;
  /** Saves the provider, with the defaults the save moves or clears. */
  save: (
    connection: ProviderConnectionRequest,
    defaultChanges: Record<string, DefaultModelRequest | null>
  ) => Promise<Response>;
}

const DECISION_PROVIDER_URL = "/api/admin/llm/decision-provider";

/** The connection fields the decision provider API takes. */
function decisionConnection(connection: ProviderConnectionRequest) {
  return {
    id: connection.id,
    provider: connection.provider,
    name: connection.name,
    api_key: connection.api_key,
    api_key_changed: connection.api_key_changed,
    api_secret: connection.api_secret,
    api_secret_changed: connection.api_secret_changed,
    api_base: connection.api_base,
  };
}

/**
 * A decision row saves through the decision provider API, which takes the
 * selected models' names and their admin names instead of the model list.
 */
export const decisionProviderRequests: ProviderRequests = {
  test: (connection, model, fallbackErrorMessage) =>
    submitLlmTestRequest(
      { ...decisionConnection(connection), model },
      fallbackErrorMessage,
      `${DECISION_PROVIDER_URL}/test`
    ),
  save: (connection, defaultChanges) => {
    // Every listed model keeps a row; `is_enabled` is its selection.
    const listed = connection.model_configurations;
    return fetch(DECISION_PROVIDER_URL, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...decisionConnection(connection),
        selected_model_names: listed
          .filter((model) => model.is_enabled)
          .map((model) => model.name),
        listed_model_names: listed.map((model) => model.name),
        display_names: Object.fromEntries(
          listed.map((model) => [model.name, model.display_name ?? null])
        ),
        default_changes: defaultChanges,
      }),
    });
  },
};

export interface SubmitProviderParams<
  T extends BaseLLMFormValues = BaseLLMFormValues,
> {
  /** Translator for the `admin.languageModels.modals` namespace. */
  t: LlmModalsTranslator;
  providerName: string;
  values: T;
  initialValues: T;
  existingLlmProvider?: LLMProviderView;
  shouldMarkAsDefault?: boolean;
  isCustomProvider?: boolean;
  setStatus: (status: Record<string, unknown>) => void;
  setSubmitting: (submitting: boolean) => void;
  onClose: () => void;
  /** Called after successful create/update + set-default. Use for cache refresh, state updates, toasts, etc. */
  onSuccess?: () => void | Promise<void>;
  /** Analytics source for tracking. @default LLMProviderConfiguredSource.ADMIN_PAGE */
  analyticsSource?: LLMProviderConfiguredSource;
  /** Other endpoints to test and save through. @default the provider
   *  endpoints. */
  requests?: ProviderRequests;
}

export async function submitProvider<T extends BaseLLMFormValues>({
  t,
  providerName,
  values,
  initialValues,
  existingLlmProvider,
  shouldMarkAsDefault,
  isCustomProvider,
  setStatus,
  setSubmitting,
  onClose,
  onSuccess,
  analyticsSource = LLMProviderConfiguredSource.ADMIN_PAGE,
  requests,
}: SubmitProviderParams<T>): Promise<void> {
  setSubmitting(true);

  const {
    test_model_name,
    api_key,
    api_secret,
    name: rawName,
    image_model_changes: imageModelChanges,
    default_changes: defaultChanges,
    image_model_candidates: imageModelCandidates,
    ...rest
  } = values;
  const testModelName =
    test_model_name ||
    values.model_configurations.find((m) => m.is_enabled)?.name ||
    "";

  const customConfigChanged = !isEqual(
    values.custom_config,
    initialValues.custom_config
  );

  const normalizedApiBase =
    typeof rest.api_base === "string" && rest.api_base.trim() === ""
      ? undefined
      : rest.api_base;

  // Insert semantics:  undefined/null/""  → null  ("no name")
  // Update semantics:  undefined          → omit  ("don't change")
  //                    null/""            → null   ("clear")
  //                    string             → string ("set")
  const nameForRequest: string | null | undefined = existingLlmProvider
    ? rawName !== undefined
      ? rawName || null
      : undefined
    : rawName || null;

  const apiKeyUnchanged =
    !!existingLlmProvider &&
    api_key === (initialValues.api_key as string | undefined);
  const apiKeyForRequest = apiKeyUnchanged ? undefined : api_key;
  // A second credential (Zoom) follows the same rules as the key. Providers
  // without one leave it out.
  const apiSecretUnchanged =
    api_secret === undefined ||
    (!!existingLlmProvider && api_secret === initialValues.api_secret);
  const apiSecretForRequest = apiSecretUnchanged ? undefined : api_secret;

  const finalValues = {
    ...rest,
    name: nameForRequest,
    api_base: normalizedApiBase,
    api_key: apiKeyForRequest,
    api_key_changed: apiKeyForRequest !== undefined,
    ...(api_secret !== undefined && {
      api_secret: apiSecretForRequest,
      api_secret_changed: apiSecretForRequest !== undefined,
    }),
    custom_config_changed: customConfigChanged,
  };
  const connection: ProviderConnectionRequest = {
    provider: providerName,
    id: existingLlmProvider?.id,
    name: nameForRequest,
    api_key: apiKeyForRequest,
    api_key_changed: apiKeyForRequest !== undefined,
    ...(api_secret !== undefined && {
      api_secret: apiSecretForRequest,
      api_secret_changed: apiSecretForRequest !== undefined,
    }),
    api_base: normalizedApiBase,
    model_configurations: values.model_configurations,
  };

  // Skip test on updates where api_key is absent (credentials not changing)
  // A provider kept only for image models has no chat model to test with.
  if (
    testModelName !== "" &&
    (!existingLlmProvider ||
      apiKeyForRequest !== undefined ||
      apiSecretForRequest !== undefined) &&
    !isEqual(finalValues, initialValues)
  ) {
    setStatus({ isTesting: true });

    // The chat test refuses a decision-only model, so a merged provider tests
    // with another selected model when it has one, and otherwise sends its
    // decision model to the decision test, which checks the live catalog.
    const isDecisionOnly = (model: ModelConfiguration | undefined) =>
      model?.supports_decisions === true && model.supports_chat === false;
    const otherSelected = values.model_configurations.find(
      (model) => model.is_enabled && !isDecisionOnly(model)
    );
    const requestedTestModel = values.model_configurations.find(
      (model) => model.name === testModelName
    );
    const effectiveTestModelName =
      isDecisionOnly(requestedTestModel) && otherSelected
        ? otherSelected.name
        : testModelName;
    const decisionOnly =
      isDecisionOnly(requestedTestModel) && otherSelected === undefined;
    const testResult = requests
      ? await requests.test(
          connection,
          effectiveTestModelName,
          t("toasts.testProviderFailed")
        )
      : decisionOnly
        ? await submitLlmTestRequest(
            {
              provider: providerName,
              id: existingLlmProvider?.id,
              api_key: apiKeyForRequest,
              api_key_changed: apiKeyForRequest !== undefined,
              // Zoom signs with a key and a secret.
              ...(api_secret !== undefined && {
                api_secret: apiSecretForRequest,
                api_secret_changed: apiSecretForRequest !== undefined,
              }),
              api_base: normalizedApiBase,
              custom_config: finalValues.custom_config,
              custom_config_changed: customConfigChanged,
              model: effectiveTestModelName,
            },
            t("toasts.testProviderFailed"),
            "/api/admin/llm/decision-provider/test"
          )
        : await submitLlmTestRequest(
            {
              provider: providerName,
              ...finalValues,
              model: effectiveTestModelName,
              base_model:
                values.model_configurations.find(
                  (m) => m.name === effectiveTestModelName
                )?.base_model ?? null,
              id: existingLlmProvider?.id,
            },
            t("toasts.testProviderFailed")
          );
    setStatus({ isTesting: false });

    if (!testResult.ok) {
      toast.error(testResult.errorMessage);
      setSubmitting(false);
      return;
    }
  }

  // ── Create/update provider ──────────────────────────────────────────
  // One request: the provider, its image models and the defaults it moves
  // save in one transaction, or not at all.
  // The backend makes it the chat default only if it can serve chat.
  const chatDefaultCandidate =
    shouldMarkAsDefault && testModelName !== "" ? testModelName : undefined;
  // A request that never gets a response (e.g. offline) fails like a
  // rejected save, so the modal does not hang in its saving state.
  let response: Response;
  try {
    response = requests
      ? await requests.save(connection, defaultChanges ?? {})
      : await fetch(
          `${SWR_KEYS.adminLlmProviders}${
            existingLlmProvider ? "" : "?is_creation=true"
          }`,
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              provider: providerName,
              ...finalValues,
              id: existingLlmProvider?.id,
              default_changes: defaultChanges ?? {},
              chat_default_candidate: chatDefaultCandidate,
              image_models: imageModelsRequest(
                imageModelChanges,
                disabledInChat(
                  initialValues.model_configurations,
                  values.model_configurations
                ),
                imageModelCandidates
              ),
            }),
          }
        );
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    toast.error(
      existingLlmProvider
        ? t("toasts.providerUpdateFailed", { message })
        : t("toasts.providerEnableFailed", { message })
    );
    setSubmitting(false);
    return;
  }

  if (!response.ok) {
    const errorMsg = (await response.json().catch(() => ({}))).detail;
    const fullErrorMsg = existingLlmProvider
      ? t("toasts.providerUpdateFailed", { message: errorMsg })
      : t("toasts.providerEnableFailed", { message: errorMsg });
    toast.error(fullErrorMsg);
    setSubmitting(false);
    return;
  }

  const knownProviders = new Set<string>(Object.values(LLMProviderName));
  track(AnalyticsEvent.CONFIGURED_LLM_PROVIDER, {
    provider: knownProviders.has(providerName) ? providerName : "custom",
    is_creation: !existingLlmProvider,
    source: analyticsSource,
  });

  if (onSuccess) await onSuccess();

  setSubmitting(false);
  onClose();
}
