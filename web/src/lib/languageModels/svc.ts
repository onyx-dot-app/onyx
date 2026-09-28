/**
 * LLM action functions for mutations and model fetching.
 *
 * These are async functions for one-off actions that don't need SWR caching.
 *
 * Endpoints:
 * - /api/admin/llm/default - Set the default LLM model
 * - /api/admin/llm/provider/{id} - Delete an LLM provider
 * - /api/admin/llm/{provider}/available-models - Fetch available models for a provider
 */

import type { DefaultModel } from "@onyx-ai/shared/api";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { ErrorResponseBody } from "@/lib/fetcher";
import {
  LLMProviderName,
  type ModelConfiguration,
  type OllamaModelResponse,
  type OpenRouterModelResponse,
  type BedrockModelResponse,
  type LMStudioModelResponse,
  type LiteLLMProxyModelResponse,
  type BifrostModelResponse,
  type BedrockFetchParams,
  type OllamaFetchParams,
  type LMStudioFetchParams,
  type OpenRouterFetchParams,
  type LiteLLMProxyFetchParams,
  type BifrostFetchParams,
  type OpenAICompatibleFetchParams,
  type OpenAICompatibleModelResponse,
  type NebiusTokenfactoryFetchParams,
  type NebiusTokenfactoryModelResponse,
  type PortkeyFetchParams,
  type PortkeyModelResponse,
  type VercelAIGatewayFetchParams,
  type VercelAIGatewayModelResponse,
} from "@/lib/languageModels/types";

/**
 * Set the default LLM model.
 * @param providerId - The provider ID
 * @param modelName - The model name within that provider
 * @throws Error with the detail message from the API on failure
 */
export async function setDefaultLlmModel(
  providerId: number,
  modelName: string
): Promise<void> {
  const response = await fetch("/api/admin/llm/default", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      provider_id: providerId,
      model_name: modelName,
    }),
  });

  if (!response.ok) {
    const errorMsg = (await response.json()).detail;
    throw new Error(errorMsg);
  }
}

export async function setDefaultChatNamingModel(
  providerId: number,
  modelName: string
): Promise<void> {
  const response = await fetch("/api/admin/llm/default-chat-naming", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      provider_id: providerId,
      model_name: modelName,
    }),
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

export async function deleteDefaultChatNamingModel(): Promise<void> {
  const response = await fetch("/api/admin/llm/default-chat-naming", {
    method: "DELETE",
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

export async function setDefaultMemoryDreamingModel(
  providerId: number,
  modelName: string
): Promise<void> {
  const response = await fetch("/api/admin/llm/default-memory-dreaming", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      provider_id: providerId,
      model_name: modelName,
    }),
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

export async function deleteDefaultMemoryDreamingModel(): Promise<void> {
  const response = await fetch("/api/admin/llm/default-memory-dreaming", {
    method: "DELETE",
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

export async function setDefaultSearchSelectionModel(
  providerId: number,
  modelName: string
): Promise<void> {
  const response = await fetch("/api/admin/llm/default-search-selection", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      provider_id: providerId,
      model_name: modelName,
    }),
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

export async function deleteDefaultSearchSelectionModel(): Promise<void> {
  const response = await fetch("/api/admin/llm/default-search-selection", {
    method: "DELETE",
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

export async function setDefaultAutoApprovalModel(
  providerId: number,
  modelName: string
): Promise<void> {
  const response = await fetch("/api/admin/llm/default-auto-approval", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      provider_id: providerId,
      model_name: modelName,
    }),
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

export async function deleteDefaultAutoApprovalModel(): Promise<void> {
  const response = await fetch("/api/admin/llm/default-auto-approval", {
    method: "DELETE",
  });

  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

/**
 * Moves (a model) or clears (null) several deployment defaults at once, by
 * the backend's `ModelRole`, e.g. before deleting the provider that holds them.
 */
export async function updateDefaults(
  defaultChanges: Record<string, DefaultModel | null>
): Promise<void> {
  const response = await fetch("/api/admin/llm/defaults", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ default_changes: defaultChanges }),
  });
  if (!response.ok) {
    const errorData: ErrorResponseBody = await response.json();
    throw new Error(errorData.detail);
  }
}

/**
 * Delete an LLM provider.
 * @param providerId - The provider ID to delete
 * @param force - Force delete even if this is the default provider
 * @throws Error with the detail message from the API on failure
 */
export async function deleteLlmProvider(
  providerId: number,
  force = false
): Promise<void> {
  const url = force
    ? `${SWR_KEYS.adminLlmProviders}/${providerId}?force=true`
    : `${SWR_KEYS.adminLlmProviders}/${providerId}`;
  const response = await fetch(url, { method: "DELETE" });

  if (!response.ok) {
    const errorMsg = (await response.json()).detail;
    throw new Error(errorMsg);
  }
}

/** Aggregator providers that host models from multiple vendors. */
export const AGGREGATOR_PROVIDERS = new Set([
  "bedrock",
  "bedrock_converse",
  "openrouter",
  "ollama_chat",
  "lm_studio",
  "litellm_proxy",
  "bifrost",
  "openai_compatible",
  "vercel_ai_gateway",
  "truefoundry",
  "requesty",
  "vertex_ai",
]);

export const isAnthropic = (provider: string, modelName?: string) =>
  provider === LLMProviderName.ANTHROPIC ||
  !!modelName?.toLowerCase().includes("claude");

/**
 * Fetches Bedrock models directly without any form state dependencies.
 * Uses snake_case params to match API structure.
 */
export const fetchBedrockModels = async (
  params: BedrockFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  if (!params.aws_region_name) {
    return { models: [], error: "AWS region is required" };
  }

  try {
    const response = await fetch("/api/admin/llm/bedrock/available-models", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        aws_region_name: params.aws_region_name,
        aws_access_key_id: params.aws_access_key_id,
        aws_secret_access_key: params.aws_secret_access_key,
        aws_bearer_token_bedrock: params.aws_bearer_token_bedrock,
        aws_role_name: params.aws_role_name,
        aws_external_id: params.aws_external_id,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch {}
      return { models: [], error: errorMessage };
    }

    const data: BedrockModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: false,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: false,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/**
 * Fetches Ollama models directly without any form state dependencies.
 * Uses snake_case params to match API structure.
 */
export const fetchOllamaModels = async (
  params: OllamaFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }

  try {
    const response = await fetch("/api/admin/llm/ollama/available-models", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        api_base: apiBase,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch {}
      return { models: [], error: errorMessage };
    }

    const data: OllamaModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: false,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/**
 * Fetches OpenRouter models directly without any form state dependencies.
 * Uses snake_case params to match API structure.
 */
export async function fetchTypeSafeModels(params: {
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}): Promise<ModelConfiguration[]> {
  const response = await fetch("/api/admin/llm/typesafe/available-models", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      api_key: params.api_key,
      provider_id: params.provider_id,
    }),
    signal: params.signal,
  });
  if (!response.ok) {
    const error: ErrorResponseBody = await response.json();
    throw new Error(error.detail || error.message || response.statusText);
  }
  const models: OpenRouterModelResponse[] = await response.json();
  return models.map(({ display_name, ...model }) => ({
    ...model,
    // A discovered model has no saved row: its name is a starter only.
    starter_display_name: display_name,
    is_enabled: true,
    supports_reasoning: false,
  }));
}

export const fetchOpenRouterModels = async (
  params: OpenRouterFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  const apiKey = params.api_key;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }
  if (!apiKey) {
    return { models: [], error: "API Key is required" };
  }

  try {
    const response = await fetch("/api/admin/llm/openrouter/available-models", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        api_base: apiBase,
        api_key: apiKey,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch (jsonError) {
        console.warn(
          "Failed to parse OpenRouter model fetch error response",
          jsonError
        );
      }
      return { models: [], error: errorMessage };
    }

    const data: OpenRouterModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: false,
      is_router: modelData.is_router,
      supports_chat: modelData.supports_chat,
      supports_decisions: modelData.supports_decisions,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/**
 * Fetches LM Studio models directly without any form state dependencies.
 * Uses snake_case params to match API structure.
 */
export const fetchLMStudioModels = async (
  params: LMStudioFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }

  try {
    const response = await fetch("/api/admin/llm/lm-studio/available-models", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        api_base: apiBase,
        api_key: params.api_key,
        api_key_changed: params.api_key_changed ?? false,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch (jsonError) {
        console.warn(
          "Failed to parse LM Studio model fetch error response",
          jsonError
        );
      }
      return { models: [], error: errorMessage };
    }

    const data: LMStudioModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: modelData.supports_reasoning,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/**
 * Fetches Bifrost models directly without any form state dependencies.
 * Uses snake_case params to match API structure.
 */
export const fetchBifrostModels = async (
  params: BifrostFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }

  try {
    const response = await fetch("/api/admin/llm/bifrost/available-models", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        api_base: apiBase,
        api_key: params.api_key,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch (jsonError) {
        console.warn(
          "Failed to parse Bifrost model fetch error response",
          jsonError
        );
      }
      return { models: [], error: errorMessage };
    }

    const data: BifrostModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: modelData.supports_reasoning,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/** Fetches models from a generic OpenAI-compatible server. */
export const fetchOpenAICompatibleModels = (
  params: OpenAICompatibleFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> =>
  fetchOpenAIShapedModels(
    "/api/admin/llm/openai-compatible/available-models",
    "OpenAI-compatible",
    params
  );

/** Fetches the ready deployments of an Azure resource, by deployment name,
 * each with its base model: chat deployments, then image generation
 * deployments (flagged `supports_image_generation`). `api_base` is the
 * resource origin. */
export const fetchAzureModels = (
  params: OpenAICompatibleFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> =>
  fetchOpenAIShapedModels(
    "/api/admin/llm/azure/available-models",
    "Azure",
    params
  );

/** Fetches the models a TrueFoundry token can reach from the gateway's
 * OpenAI-shaped /models listing. */
export const fetchTrueFoundryModels = (
  params: OpenAICompatibleFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> =>
  fetchOpenAIShapedModels(
    "/api/admin/llm/truefoundry/available-models",
    "TrueFoundry",
    params
  );

/** Fetches models from a Requesty router: managed models plus the /v1/models
 * catalog. Both lists are public, so this works before a key is entered. */
export const fetchRequestyModels = (
  params: OpenAICompatibleFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> =>
  fetchOpenAIShapedModels(
    "/api/admin/llm/requesty/available-models",
    "Requesty",
    params
  );

const fetchOpenAIShapedModels = async (
  endpoint: string,
  sourceName: string,
  params: OpenAICompatibleFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }

  try {
    const response = await fetch(endpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        api_base: apiBase,
        api_key: params.api_key,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch (jsonError) {
        console.warn(
          `Failed to parse ${sourceName} model fetch error response`,
          jsonError
        );
      }
      return { models: [], error: errorMessage };
    }

    const data: OpenAICompatibleModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      base_model: modelData.base_model ?? null,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: modelData.supports_reasoning,
      supports_image_generation: modelData.supports_image_generation ?? false,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/**
 * Fetches LiteLLM Proxy models directly without any form state dependencies.
 * Uses snake_case params to match API structure.
 */
export const fetchLiteLLMProxyModels = async (
  params: LiteLLMProxyFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  const apiKey = params.api_key;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }
  if (!apiKey) {
    return { models: [], error: "API Key is required" };
  }

  try {
    const response = await fetch("/api/admin/llm/litellm/available-models", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        api_base: apiBase,
        api_key: apiKey,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch {}
      return { models: [], error: errorMessage };
    }

    const data: LiteLLMProxyModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.model_name,
      starter_display_name: null,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: modelData.supports_reasoning,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/**
 * Fetches models for a provider. Accepts form values directly and maps them
 * to the expected fetch params format internally.
 */
export const fetchModels = async (
  providerName: string,
  formValues: {
    api_base?: string;
    api_key?: string;
    api_key_changed?: boolean;
    id?: number;
    custom_config?: Record<string, string>;
    model_configurations?: ModelConfiguration[];
  },
  signal?: AbortSignal
) => {
  const customConfig = formValues.custom_config || {};

  switch (providerName) {
    case LLMProviderName.BEDROCK:
      return fetchBedrockModels({
        aws_region_name: customConfig.AWS_REGION_NAME || "",
        aws_access_key_id: customConfig.AWS_ACCESS_KEY_ID,
        aws_secret_access_key: customConfig.AWS_SECRET_ACCESS_KEY,
        aws_bearer_token_bedrock: customConfig.AWS_BEARER_TOKEN_BEDROCK,
        aws_role_name: customConfig.AWS_ROLE_NAME,
        aws_external_id: customConfig.AWS_EXTERNAL_ID,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.OLLAMA_CHAT:
      return fetchOllamaModels({
        api_base: formValues.api_base,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.LM_STUDIO:
      return fetchLMStudioModels({
        api_base: formValues.api_base,
        api_key: formValues.custom_config?.LM_STUDIO_API_KEY,
        api_key_changed: formValues.api_key_changed ?? false,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.OPENROUTER:
      return fetchOpenRouterModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.LITELLM_PROXY:
      return fetchLiteLLMProxyModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.BIFROST:
      return fetchBifrostModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.OPENAI_COMPATIBLE:
      return fetchOpenAICompatibleModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.NEBIUS_TOKENFACTORY:
      return fetchNebiusTokenfactoryModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.PORTKEY:
      return fetchPortkeyModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.VERCEL_AI_GATEWAY:
      return fetchVercelAIGatewayModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.TRUEFOUNDRY:
      return fetchTrueFoundryModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    case LLMProviderName.REQUESTY:
      return fetchRequestyModels({
        api_base: formValues.api_base,
        api_key: formValues.api_key,
        provider_id: formValues.id,
        signal,
      });
    default:
      return { models: [], error: `Unknown provider: ${providerName}` };
  }
};

/**
 * Fetches models from a Nebius Token Factory provider (/v1/models). Carries
 * the per-model tool/function-calling capability so the chat path can skip
 * tools for models that don't support them.
 */
export const fetchNebiusTokenfactoryModels = async (
  params: NebiusTokenfactoryFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }

  try {
    const response = await fetch(
      "/api/admin/llm/nebius-tokenfactory/available-models",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          api_base: apiBase,
          api_key: params.api_key,
          provider_id: params.provider_id,
        }),
        signal: params.signal,
      }
    );

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch (jsonError) {
        console.warn(
          "Failed to parse Nebius Token Factory model fetch error response",
          jsonError
        );
      }
      return { models: [], error: errorMessage };
    }

    const data: NebiusTokenfactoryModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: modelData.supports_reasoning,
      quantization: modelData.quantization,
      country_code: modelData.country_code,
      requests_per_minute: modelData.requests_per_minute,
      supported_features: modelData.supported_features,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/**
 * Fetches models from the Vercel AI Gateway catalog. The catalog is public, so
 * this works before an API key is entered.
 */
export const fetchVercelAIGatewayModels = async (
  params: VercelAIGatewayFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  try {
    const response = await fetch(
      "/api/admin/llm/vercel-ai-gateway/available-models",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          api_base: params.api_base,
          api_key: params.api_key,
          provider_id: params.provider_id,
        }),
        signal: params.signal,
      }
    );

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch (jsonError) {
        console.warn(
          "Failed to parse Vercel AI Gateway model fetch error response",
          jsonError
        );
      }
      return { models: [], error: errorMessage };
    }

    const data: VercelAIGatewayModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      supports_chat: modelData.supports_chat,
      supports_decisions: modelData.supports_decisions,
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: modelData.supports_reasoning,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

/** Fetches models from a Portkey gateway; same endpoint for every API surface. */
export const fetchPortkeyModels = async (
  params: PortkeyFetchParams
): Promise<{ models: ModelConfiguration[]; error?: string }> => {
  const apiBase = params.api_base;
  if (!apiBase) {
    return { models: [], error: "API Base is required" };
  }

  try {
    const response = await fetch("/api/admin/llm/portkey/available-models", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        api_base: apiBase,
        api_key: params.api_key,
        provider_id: params.provider_id,
      }),
      signal: params.signal,
    });

    if (!response.ok) {
      let errorMessage = "Failed to fetch models";
      try {
        const errorData: ErrorResponseBody = await response.json();
        errorMessage = errorData.detail || errorData.message || errorMessage;
      } catch (jsonError) {
        console.warn(
          "Failed to parse Portkey model fetch error response",
          jsonError
        );
      }
      return { models: [], error: errorMessage };
    }

    const data: PortkeyModelResponse[] = await response.json();
    const models: ModelConfiguration[] = data.map((modelData) => ({
      name: modelData.name,
      // A discovered model has no saved row: its name is a starter only.
      starter_display_name: modelData.display_name,
      is_enabled: true,
      max_input_tokens: modelData.max_input_tokens,
      supports_image_input: modelData.supports_image_input,
      supports_reasoning: modelData.supports_reasoning,
    }));

    return { models };
  } catch (error) {
    const errorMessage =
      error instanceof Error ? error.message : "Unknown error";
    return { models: [], error: errorMessage };
  }
};

export async function updateModelRouting(update: {
  model_routing_enabled?: boolean;
  model_routing_model_configuration_id?: number | null;
}): Promise<void> {
  const response: Response = await fetch("/api/admin/llm/model-routing", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(update),
  });
  if (!response.ok) {
    const errorData: ErrorResponseBody = await response
      .json()
      .catch(() => ({}));
    throw new Error(
      errorData.detail || errorData.message || "Failed to update model routing"
    );
  }
}
