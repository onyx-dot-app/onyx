import type { IconFunctionComponent } from "@opal/types";
import { SvgCpu, SvgPlug, SvgServer } from "@opal/icons";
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
  SvgRequesty,
  SvgTrueFoundry,
  SvgTypeSafe,
  SvgVercel,
  SvgZoom,
} from "@opal/logos";
import { ZAIIcon } from "@/components/icons/icons";
import { LLMProviderName } from "@/lib/languageModels/types";
import OpenAIModal from "@/sections/modals/languageModels/OpenAIModal";
import TypeSafeModal from "@/sections/modals/languageModels/TypeSafeModal";
import ZoomModal from "@/sections/modals/languageModels/ZoomModal";
import OpenAIVoiceModal from "@/sections/modals/languageModels/OpenAIVoiceModal";
import {
  OpenAIDecisionModal,
  OpenRouterDecisionModal,
  VercelAIGatewayDecisionModal,
  ZoomDecisionModal,
} from "@/sections/modals/languageModels/DecisionModals";
import AzureSpeechModal from "@/sections/modals/languageModels/AzureSpeechModal";
import ElevenLabsModal from "@/sections/modals/languageModels/ElevenLabsModal";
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
import RequestyModal from "@/sections/modals/languageModels/RequestyModal";
import type { ProviderEntry } from "@/lib/languageModels/types";

export const PROVIDERS: Record<string, ProviderEntry> = {
  [LLMProviderName.TYPESAFE]: {
    decisionOnly: true,
    icon: SvgTypeSafe,
    productName: "System One",
    companyName: "TypeSafe AI",
    Modal: TypeSafeModal,
  },
  // Zoom AI Decisions and Zoom Scribe are separate providers, each with its
  // own key and secret.
  [LLMProviderName.ZOOM_AI]: {
    decisionOnly: true,
    icon: SvgZoom,
    productName: "Zoom AI Services",
    companyName: "Zoom",
    decisionProductName: "Zoom AI Decisions",
    voiceProductName: "Zoom Scribe",
    voice: {
      apiKeyUrl: "https://developers.zoom.us/docs/ai-services/",
      docsUrl: "https://developers.zoom.us/docs/ai-services/",
      sttLanguageOptions: [
        "en-US",
        "zh-CN",
        "ja-JP",
        "es-ES",
        "it-IT",
        "fr-FR",
        "de-DE",
        "ar-SA",
        "ar-AE",
        "pt-BR",
        "pt-PT",
      ],
    },
    // Zoom's one provider is a voice row: a decision row saves only its
    // decision models.
    mergedPurpose: "voice",
    Modal: ZoomModal,
    DecisionModal: ZoomDecisionModal,
    VoiceModal: ZoomModal,
  },
  [LLMProviderName.AZURE_SPEECH]: {
    voiceOnly: true,
    icon: SvgAzure,
    productName: "Azure Speech",
    companyName: "Microsoft Azure",
    voice: {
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
    Modal: AzureSpeechModal,
  },
  [LLMProviderName.ELEVENLABS]: {
    voiceOnly: true,
    icon: SvgElevenLabs,
    productName: "ElevenLabs",
    companyName: "ElevenLabs",
    voice: {
      apiKeyUrl: "https://elevenlabs.io/app/settings/api-keys",
      docsUrl: "https://elevenlabs.io/docs",
      voiceDocsUrl: {
        url: "https://elevenlabs.io/docs/voices/premade-voices",
        label: "ElevenLabs",
      },
    },
    Modal: ElevenLabsModal,
  },
  [LLMProviderName.OPENAI]: {
    icon: SvgOpenAI,
    productName: "GPT",
    companyName: "OpenAI",
    decisionProductName: "OpenAI Decisions",
    voiceProductName: "Whisper & TTS",
    voice: {
      apiKeyUrl: "https://platform.openai.com/api-keys",
      docsUrl: "https://platform.openai.com/docs/guides/text-to-speech",
      voiceDocsUrl: {
        url: "https://platform.openai.com/docs/guides/text-to-speech#voice-options",
        label: "OpenAI",
      },
    },
    mergedPurpose: "chat",
    Modal: OpenAIModal,
    DecisionModal: OpenAIDecisionModal,
    VoiceModal: OpenAIVoiceModal,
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
    productName: "Azure",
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
    decisionProductName: "OpenRouter Decisions",
    mergedPurpose: "chat",
    Modal: OpenRouterModal,
    DecisionModal: OpenRouterDecisionModal,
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
    decisionProductName: "Vercel AI Gateway Decisions",
    mergedPurpose: "chat",
    Modal: VercelAIGatewayModal,
    DecisionModal: VercelAIGatewayDecisionModal,
  },
  [LLMProviderName.TRUEFOUNDRY]: {
    icon: SvgTrueFoundry,
    productName: "TrueFoundry",
    companyName: "TrueFoundry",
    Modal: TrueFoundryModal,
  },
  [LLMProviderName.REQUESTY]: {
    icon: SvgRequesty,
    productName: "Requesty",
    companyName: "Requesty",
    Modal: RequestyModal,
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
  LLMProviderName.REQUESTY,
  LLMProviderName.VERTEX_AI,
]);

export const MODEL_ICON_MAP: Record<string, IconFunctionComponent> = {
  [LLMProviderName.TYPESAFE]: SvgTypeSafe,
  [LLMProviderName.ZOOM_AI]: SvgZoom,
  [LLMProviderName.AZURE_SPEECH]: SvgAzure,
  [LLMProviderName.ELEVENLABS]: SvgElevenLabs,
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
  [LLMProviderName.REQUESTY]: SvgRequesty,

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
