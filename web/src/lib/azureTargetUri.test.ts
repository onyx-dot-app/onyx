import {
  buildTargetUri,
  isAzureSpeechEndpoint,
  isValidAzureTargetUri,
  parseAzureTargetUri,
} from "@/lib/azureTargetUri";
import { LLMProviderView } from "@/lib/languageModels/types";

const baseProvider: LLMProviderView = {
  id: 1,
  name: "azure",
  provider: "azure",
  api_key: "sk-test",
  api_base: "https://my-resource.openai.azure.com",
  api_version: "2025-01-01-preview",
  custom_config: null,
  is_public: true,
  is_auto_mode: true,
  groups: [],
  personas: [],
  deployment_name: null,
  model_configurations: [],
};

/** What the Azure form saves for an endpoint, as a provider row. */
const saved = (uri: string): LLMProviderView => {
  const { url, apiVersion, deploymentName } = parseAzureTargetUri(uri);
  return {
    ...baseProvider,
    api_base: url.origin,
    api_version: apiVersion,
    deployment_name: deploymentName || null,
  };
};

const HOSTS = [
  "https://my-resource.services.ai.azure.com",
  "https://my-resource.openai.azure.com",
  "https://my-resource.cognitiveservices.azure.com",
  "https://my-resource.openai.azure.us",
  "https://llm-gateway.example.com",
];

describe("v1 endpoints", () => {
  const paths = [
    "",
    "/",
    "/models",
    "/models/",
    "/models/chat/completions?api-version=2024-05-01-preview",
    "/anthropic",
    "/anthropic/v1/messages",
    "/openai/v1/",
    "/openai/v1/chat/completions",
  ];

  it.each(HOSTS.flatMap((host) => paths.map((path) => [host, path])))(
    "accepts %s%s, saves the origin with api_version v1, and reopens as the origin",
    (host, path) => {
      const uri = `${host}${path}`;
      expect(isValidAzureTargetUri(uri)).toBe(true);
      expect(isAzureSpeechEndpoint(uri)).toBe(false);

      const provider = saved(uri);
      expect(provider.api_base).toBe(host);
      expect(provider.api_version).toBe("v1");
      expect(provider.deployment_name).toBeNull();
      expect(buildTargetUri(provider)).toBe(host);
      expect(saved(buildTargetUri(provider))).toEqual(provider);
    }
  );

  it("keeps an explicit api-version of a v1 endpoint", () => {
    const provider = saved(
      "https://my-resource.openai.azure.com/openai/v1/?api-version=preview"
    );
    expect(provider.api_base).toBe("https://my-resource.openai.azure.com");
    expect(provider.api_version).toBe("preview");
    expect(saved(buildTargetUri(provider))).toEqual(provider);
  });

  it.each([
    "https://my-resource-eastus2.services.ai.azure.com",
    "https://my-resource-eastus2.openai.azure.com",
    "https://my-resource-eastus2.cognitiveservices.azure.com",
  ])("accepts the Claude Target URI on %s", (host) => {
    const provider = saved(`${host}/anthropic/v1/messages`);

    expect(provider.api_base).toBe(host);
    expect(provider.api_version).toBe("v1");
    expect(provider.deployment_name).toBeNull();
    expect(buildTargetUri(provider)).toBe(host);
  });
});

describe("dated Target URIs", () => {
  it.each(HOSTS)(
    "keeps the deployment and api-version of a deployment Target URI on %s",
    (host) => {
      const uri = `${host}/openai/deployments/GPT-6-Sol/chat/completions?api-version=2025-01-01-preview`;
      expect(isValidAzureTargetUri(uri)).toBe(true);

      const provider = saved(uri);
      expect(provider.api_base).toBe(host);
      expect(provider.api_version).toBe("2025-01-01-preview");
      expect(provider.deployment_name).toBe("gpt-6-sol");
      expect(saved(buildTargetUri(provider))).toEqual(provider);
    }
  );

  it("keeps the api-version of a responses URL without a deployment", () => {
    const provider = saved(
      "https://my-resource.openai.azure.com/openai/responses?api-version=2025-04-01-preview"
    );

    expect(provider.api_version).toBe("2025-04-01-preview");
    expect(provider.deployment_name).toBeNull();
    expect(saved(buildTargetUri(provider))).toEqual(provider);
  });
});

describe("buildTargetUri", () => {
  it("returns an empty string when api_base or api_version is missing", () => {
    expect(buildTargetUri(undefined)).toBe("");
    expect(buildTargetUri({ ...baseProvider, api_base: null })).toBe("");
    expect(buildTargetUri({ ...baseProvider, api_version: null })).toBe("");
  });

  it.each(["2025-01-01-preview", "preview"])(
    "reopens a per-model provider with api_version %s unchanged and without a fabricated deployment (#13590)",
    (apiVersion) => {
      const provider = { ...baseProvider, api_version: apiVersion };
      const uri = buildTargetUri(provider);

      expect(uri).not.toContain("/openai/deployments/");
      expect(saved(uri)).toEqual(provider);
    }
  );
});

describe("endpoint validation", () => {
  it.each(["not a url", "ftp://my-resource.openai.azure.com"])(
    "rejects %s",
    (uri) => {
      expect(isValidAzureTargetUri(uri)).toBe(false);
    }
  );

  it("accepts an http gateway endpoint", () => {
    expect(isValidAzureTargetUri("http://llm-gateway.internal:8080")).toBe(
      true
    );
  });

  it.each([
    "https://westus.stt.speech.microsoft.com/",
    "https://westus.tts.speech.microsoft.com/cognitiveservices/v1",
  ])("flags the Azure Speech endpoint %s", (uri) => {
    expect(isAzureSpeechEndpoint(uri)).toBe(true);
  });

  it("leaves other Azure AI services endpoints to the Azure form", () => {
    expect(
      isAzureSpeechEndpoint("https://westus.api.cognitive.microsoft.com/")
    ).toBe(false);
  });
});
