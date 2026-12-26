import { LLMProviderView } from "@/lib/languageModels/types";

const getApiVersionParam = (url: URL): string => {
  const directApiVersion = url.searchParams.get("api-version");
  if (directApiVersion?.trim()) {
    return directApiVersion.trim();
  }

  let normalized: string | null = null;
  url.searchParams.forEach((value, key) => {
    if (normalized) {
      return;
    }
    if (key.toLowerCase() === "api-version" && value?.trim()) {
      normalized = value.trim();
    }
  });

  return normalized ?? "";
};

/** Azure's v1 API needs no dated api-version. */
const AZURE_V1_API_VERSION = "v1";

const SPEECH_HOST_PATTERN = /\.(stt|tts)\.speech\.microsoft\.com$/i;

/** True for an Azure Speech endpoint, which belongs to the voice provider. */
export const isAzureSpeechEndpoint = (rawUri: string): boolean => {
  try {
    return SPEECH_HOST_PATTERN.test(new URL(rawUri).hostname);
  } catch {
    return false;
  }
};

/**
 * Reads an endpoint or Target URI of an Azure OpenAI or Azure AI Foundry
 * resource. Every host and path of a resource serves the same deployments, so
 * Onyx keeps only the origin. A deployment Target URI
 * (`/openai/deployments/<d>/...?api-version=X`) keeps its deployment and
 * api-version, and `/openai/responses?api-version=X` and
 * `/openai/v1/?api-version=X` keep their api-version.
 * Any other URL uses the v1 API, which sends each model to the deployment of
 * that name.
 */
export const parseAzureTargetUri = (
  rawUri: string
): { url: URL; apiVersion: string; deploymentName: string } => {
  const url = new URL(rawUri);
  const apiVersion = getApiVersionParam(url);
  const deployment = url.pathname.match(/\/openai\/deployments\/([^/]+)/i)?.[1];
  if (apiVersion && deployment) {
    return { url, apiVersion, deploymentName: deployment.toLowerCase() };
  }
  if (apiVersion && /\/openai\/(responses|v1)(\/|$)/i.test(url.pathname)) {
    return { url, apiVersion, deploymentName: "" };
  }
  return { url, apiVersion: AZURE_V1_API_VERSION, deploymentName: "" };
};

/** An http or https URL. Hosts are not restricted: sovereign clouds, custom
 * domains and API gateways serve Azure resources too. */
export const isValidAzureTargetUri = (rawUri: string): boolean => {
  try {
    const url = new URL(rawUri);
    return (
      (url.protocol === "https:" || url.protocol === "http:") &&
      Boolean(url.hostname)
    );
  } catch {
    return false;
  }
};

/**
 * The endpoint that pre-fills the edit form of an existing provider, built so
 * that saving it unchanged keeps the same `api_base`, `api_version` and
 * `deployment_name`. A per-model provider must not get a fabricated
 * deployment: one saved deployment routes every model to it and breaks the
 * provider with Azure `DeploymentNotFound` (issue #13590).
 */
export const buildTargetUri = (
  existingLlmProvider?: LLMProviderView
): string => {
  if (!existingLlmProvider?.api_base || !existingLlmProvider?.api_version) {
    return "";
  }

  const { api_base, api_version, deployment_name } = existingLlmProvider;

  if (deployment_name) {
    return `${api_base}/openai/deployments/${deployment_name}/chat/completions?api-version=${api_version}`;
  }

  if (api_version === AZURE_V1_API_VERSION) {
    return api_base;
  }

  return `${api_base}/openai/responses?api-version=${api_version}`;
};
