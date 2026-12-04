import type { IconFunctionComponent } from "@opal/types";
import { SvgCpu, SvgMicrophone, SvgPlug, SvgServer } from "@opal/icons";
import {
  SvgBifrost,
  SvgElevenLabs,
  SvgOpenAI,
  SvgClaude,
  SvgOllama,
  SvgAWS,
  SvgOpenRouter,
  SvgAzure,
  SvgGemini,
  SvgLiteLLM,
  SvgLMStudio,
  SvgMicrosoft,
  SvgMistral,
  SvgDeepSeek,
  SvgQwen,
  SvgGoogle,
  SvgNebius,
  SvgPortkey,
  SvgTrueFoundry,
  SvgTypeSafe,
  SvgVercel,
  SvgZoom,
} from "@opal/logos";
import { ZAIIcon } from "@/components/icons/icons";
import { LLMProviderName } from "@/lib/languageModels/types";
import OpenAIModal from "@/sections/modals/languageModels/OpenAIModal";
import TypeSafeModal from "@/sections/modals/languageModels/TypeSafeModal";
import ZoomDecisionModal from "@/sections/modals/languageModels/ZoomDecisionModal";
import AnthropicModal from "@/sections/modals/languageModels/AnthropicModal";
import OllamaModal from "@/sections/modals/languageModels/OllamaModal";
import AzureModal from "@/sections/modals/languageModels/AzureModal";
import BedrockModal from "@/sections/modals/languageModels/BedrockModal";
import VertexAIModal from "@/sections/modals/languageModels/VertexAIModal";
import OpenRouterModal from "@/sections/modals/languageModels/OpenRouterModal";
import CustomModal from "@/sections/modals/languageModels/CustomModal";
import LMStudioModal from "@/sections/modals/languageModels/LMStudioModal";
import LiteLLMProxyModal from "@/sections/modals/languageModels/LiteLLMProxyModal";
import BifrostModal from "@/sections/modals/languageModels/BifrostModal";
import OpenAICompatibleModal from "@/sections/modals/languageModels/OpenAICompatibleModal";
import NebiusTokenfactoryModal from "@/sections/modals/languageModels/NebiusTokenfactoryModal";
import PortkeyModal from "@/sections/modals/languageModels/PortkeyModal";
import VercelAIGatewayModal from "@/sections/modals/languageModels/VercelAIGatewayModal";
import TrueFoundryModal from "@/sections/modals/languageModels/TrueFoundryModal";
import type {
  ProviderEntry,
  VoiceProviderEntry,
} from "@/lib/languageModels/types";

// ─── Text (LLM) providers ────────────────────────────────────────────────────

export const PROVIDERS: Record<string, ProviderEntry> = {
  [LLMProviderName.TYPESAFE]: {
    decisionOnly: true,
    icon: SvgTypeSafe,
    productName: "System One",
    companyName: "TypeSafe AI",
    Modal: TypeSafeModal,
  },
  [LLMProviderName.ZOOM_AI]: {
    decisionOnly: true,
    icon: SvgZoom,
    productName: "Zoom AI Decisions",
    companyName: "Zoom",
    Modal: ZoomDecisionModal,
  },
  [LLMProviderName.OPENAI]: {
    icon: SvgOpenAI,
    productName: "GPT",
    companyName: "OpenAI",
    Modal: OpenAIModal,
  },
  [LLMProviderName.ANTHROPIC]: {
    icon: SvgClaude,
    productName: "Claude",
    companyName: "Anthropic",
    Modal: AnthropicModal,
  },
  [LLMProviderName.VERTEX_AI]: {
    icon: SvgGemini,
    productName: "Gemini",
    companyName: "Google Cloud Vertex AI",
    Modal: VertexAIModal,
  },
  [LLMProviderName.BEDROCK]: {
    icon: SvgAWS,
    productName: "Amazon Bedrock",
    companyName: "AWS",
    Modal: BedrockModal,
  },
  [LLMProviderName.AZURE]: {
    icon: SvgAzure,
    productName: "Azure OpenAI",
    companyName: "Microsoft Azure",
    Modal: AzureModal,
  },
  [LLMProviderName.LITELLM]: {
    icon: SvgLiteLLM,
    productName: "LiteLLM",
    companyName: "LiteLLM",
    Modal: CustomModal,
  },
  [LLMProviderName.LITELLM_PROXY]: {
    icon: SvgLiteLLM,
    productName: "LiteLLM Proxy",
    companyName: "LiteLLM Proxy",
    Modal: LiteLLMProxyModal,
  },
  [LLMProviderName.OLLAMA_CHAT]: {
    icon: SvgOllama,
    productName: "Ollama",
    companyName: "Ollama",
    Modal: OllamaModal,
  },
  [LLMProviderName.OPENROUTER]: {
    icon: SvgOpenRouter,
    productName: "OpenRouter",
    companyName: "OpenRouter",
    Modal: OpenRouterModal,
  },
  [LLMProviderName.LM_STUDIO]: {
    icon: SvgLMStudio,
    productName: "LM Studio",
    companyName: "LM Studio",
    Modal: LMStudioModal,
  },
  [LLMProviderName.BIFROST]: {
    icon: SvgBifrost,
    productName: "Bifrost",
    companyName: "Bifrost",
    Modal: BifrostModal,
  },
  [LLMProviderName.OPENAI_COMPATIBLE]: {
    icon: SvgPlug,
    productName: LLMProviderName.OPENAI_COMPATIBLE,
    companyName: LLMProviderName.OPENAI_COMPATIBLE,
    copyKey: "openAICompatible",
    Modal: OpenAICompatibleModal,
  },
  [LLMProviderName.NEBIUS_TOKENFACTORY]: {
    icon: SvgNebius,
    productName: "Nebius TokenFactory",
    companyName: "Nebius",
    Modal: NebiusTokenfactoryModal,
  },
  [LLMProviderName.PORTKEY]: {
    icon: SvgPortkey,
    productName: "Portkey",
    companyName: "Portkey",
    Modal: PortkeyModal,
  },
  [LLMProviderName.VERCEL_AI_GATEWAY]: {
    icon: SvgVercel,
    productName: "Vercel AI Gateway",
    companyName: "Vercel",
    Modal: VercelAIGatewayModal,
  },
  [LLMProviderName.TRUEFOUNDRY]: {
    icon: SvgTrueFoundry,
    productName: "TrueFoundry",
    companyName: "TrueFoundry",
    Modal: TrueFoundryModal,
  },
  [LLMProviderName.CUSTOM]: {
    icon: SvgServer,
    productName: LLMProviderName.CUSTOM,
    companyName: LLMProviderName.CUSTOM,
    copyKey: "custom",
    Modal: CustomModal,
  },
};

export const DEFAULT_ENTRY: ProviderEntry = {
  icon: SvgCpu,
  productName: "",
  companyName: "",
  Modal: CustomModal,
};

// ─── Voice providers ─────────────────────────────────────────────────────────
// Keyed by the voice provider's provider_type.

export const VOICE_PROVIDERS: Record<string, VoiceProviderEntry> = {
  openai: {
    icon: SvgOpenAI,
    productName: "Whisper & TTS",
    companyName: "OpenAI",
    savedName: "OpenAI",
    apiKeyUrl: "https://platform.openai.com/api-keys",
    docsUrl: "https://platform.openai.com/docs/guides/text-to-speech",
    voiceDocsUrl: {
      url: "https://platform.openai.com/docs/guides/text-to-speech#voice-options",
      label: "OpenAI",
    },
    sttModels: [{ id: "whisper-1", name: "Whisper v1" }],
    ttsModels: [
      { id: "tts-1", name: "TTS-1" },
      { id: "tts-1-hd", name: "TTS-1 HD" },
    ],
  },
  azure: {
    icon: SvgAzure,
    productName: "Azure Speech",
    companyName: "Microsoft Azure",
    savedName: "Azure Speech Services",
    apiKeyUrl: "https://portal.azure.com/",
    docsUrl:
      "https://learn.microsoft.com/en-us/azure/ai-services/speech-service/",
    voiceDocsUrl: {
      url: "https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support?tabs=tts",
      label: "Azure",
    },
    sttLanguages: {
      docsUrl:
        "https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support?tabs=stt",
    },
  },
  elevenlabs: {
    icon: SvgElevenLabs,
    productName: "ElevenLabs",
    companyName: "ElevenLabs",
    savedName: "ElevenLabs",
    apiKeyUrl: "https://elevenlabs.io/app/settings/api-keys",
    docsUrl: "https://elevenlabs.io/docs",
    voiceDocsUrl: {
      url: "https://elevenlabs.io/docs/voices/premade-voices",
      label: "ElevenLabs",
    },
  },
  zoom: {
    icon: SvgZoom,
    productName: "Zoom Scribe",
    companyName: "Zoom",
    // Shared with Zoom AI Decisions, which reads the same row.
    savedName: "Zoom AI Services",
    apiKeyUrl: "https://developers.zoom.us/docs/ai-services/",
    docsUrl: "https://developers.zoom.us/docs/ai-services/",
    sttModels: [{ id: "scribe-live", name: "Scribe Live" }],
    requiresApiSecret: true,
    sttLanguageOptions: [
      { id: "en-US", name: "en-US" },
      { id: "zh-CN", name: "zh-CN" },
      { id: "ja-JP", name: "ja-JP" },
      { id: "es-ES", name: "es-ES" },
      { id: "it-IT", name: "it-IT" },
      { id: "fr-FR", name: "fr-FR" },
      { id: "de-DE", name: "de-DE" },
      { id: "ar-SA", name: "ar-SA" },
      { id: "ar-AE", name: "ar-AE" },
      { id: "pt-BR", name: "pt-BR" },
      { id: "pt-PT", name: "pt-PT" },
    ],
  },
};

export const DEFAULT_VOICE_ENTRY: VoiceProviderEntry = {
  icon: SvgMicrophone,
  productName: "",
  companyName: "",
  savedName: "",
};

// Providers that don't use custom_config themselves, so a non-empty
// custom_config means the provider was originally created via CustomModal.
export const CUSTOM_CONFIG_OVERRIDES = new Set<string>([
  LLMProviderName.OPENAI,
  LLMProviderName.ANTHROPIC,
  LLMProviderName.AZURE,
  LLMProviderName.OPENROUTER,
]);

// ─── Aggregator providers ────────────────────────────────────────────────────
// Providers that host models from multiple vendors (e.g. Bedrock hosts Claude,
// Llama, etc.) Used by the model-icon resolver to prioritise vendor icons.

export const AGGREGATOR_PROVIDERS = new Set([
  LLMProviderName.BEDROCK,
  "bedrock_converse",
  LLMProviderName.OPENROUTER,
  LLMProviderName.OLLAMA_CHAT,
  LLMProviderName.LM_STUDIO,
  LLMProviderName.LITELLM_PROXY,
  LLMProviderName.BIFROST,
  LLMProviderName.OPENAI_COMPATIBLE,
  LLMProviderName.NEBIUS_TOKENFACTORY,
  LLMProviderName.PORTKEY,
  LLMProviderName.VERCEL_AI_GATEWAY,
  LLMProviderName.TRUEFOUNDRY,
  LLMProviderName.VERTEX_AI,
]);

// ─── Model icons ─────────────────────────────────────────────────────────────

export const MODEL_ICON_MAP: Record<string, IconFunctionComponent> = {
  [LLMProviderName.TYPESAFE]: SvgTypeSafe,
  [LLMProviderName.ZOOM_AI]: SvgZoom,
  [LLMProviderName.OPENAI]: SvgOpenAI,
  [LLMProviderName.ANTHROPIC]: SvgClaude,
  [LLMProviderName.OLLAMA_CHAT]: SvgOllama,
  [LLMProviderName.LM_STUDIO]: SvgLMStudio,
  [LLMProviderName.OPENROUTER]: SvgOpenRouter,
  [LLMProviderName.VERTEX_AI]: SvgGemini,
  [LLMProviderName.BEDROCK]: SvgAWS,
  [LLMProviderName.LITELLM_PROXY]: SvgLiteLLM,
  [LLMProviderName.BIFROST]: SvgBifrost,
  [LLMProviderName.OPENAI_COMPATIBLE]: SvgPlug,
  [LLMProviderName.NEBIUS_TOKENFACTORY]: SvgNebius,
  [LLMProviderName.PORTKEY]: SvgPortkey,
  [LLMProviderName.VERCEL_AI_GATEWAY]: SvgVercel,
  [LLMProviderName.TRUEFOUNDRY]: SvgTrueFoundry,

  amazon: SvgAWS,
  gpt: SvgOpenAI,
  phi: SvgMicrosoft,
  mistral: SvgMistral,
  ministral: SvgMistral,
  llama: SvgCpu,
  ollama: SvgOllama,
  gemini: SvgGemini,
  deepseek: SvgDeepSeek,
  claude: SvgClaude,
  azure: SvgAzure,
  microsoft: SvgMicrosoft,
  meta: SvgCpu,
  google: SvgGoogle,
  qwen: SvgQwen,
  qwq: SvgQwen,
  zai: ZAIIcon,
  bedrock_converse: SvgAWS,
};
