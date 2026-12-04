import type { JsonValue } from "@/lib/json";

/** Whether the provider is being configured for speech-to-text or text-to-speech. */
export type ProviderMode = "stt" | "tts";

/**
 * Strip markdown formatting so TTS engines don't read syntax (e.g. "#", "*")
 * aloud literally. Shared by voice-mode auto-playback and the manual "Read
 * aloud" button so both paths sound identical.
 */
export function stripMarkdownForTTS(text: string): string {
  return text
    .replace(/\*\*/g, "") // Remove bold markers
    .replace(/\*/g, "") // Remove italic markers
    .replace(/__/g, "") // Remove underscore-bold markers
    .replace(/_/g, "") // Remove underscore-italic markers
    .replace(/`{1,3}/g, "") // Remove code markers
    .replace(/^#{1,6}\s*/gm, "") // Remove headers (line-start only)
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1") // Convert links to just text
    .replace(/\n+/g, " ") // Replace newlines with spaces
    .replace(/\s+/g, " ") // Normalize whitespace
    .trim();
}

/** Locale shape for STT languages; mirrors AZURE_LOCALE_PATTERN in backend/onyx/voice/providers/azure.py. */
export const STT_LOCALE_PATTERN = /^[A-Za-z]{2,3}(-[A-Za-z]{2,8}){1,2}$/;

/** Azure's candidate caps for STT language auto-detect: continuous LID (cloud) vs at-start (self-hosted). */
export const MAX_STT_LANGUAGES = 10;
export const MAX_AT_START_STT_LANGUAGES = 4;

const AZURE_CLOUD_HOST_SUFFIXES = [
  ".speech.microsoft.com",
  ".api.cognitive.microsoft.com",
  ".cognitiveservices.azure.com",
];

/** Mirrors _is_azure_cloud_url in backend/onyx/voice/providers/azure.py. */
function isAzureCloudUrl(uri: string): boolean {
  try {
    const hostname = new URL(uri).hostname.toLowerCase();
    return AZURE_CLOUD_HOST_SUFFIXES.some((suffix) =>
      hostname.endsWith(suffix)
    );
  } catch {
    return false;
  }
}

/** Language cap for the endpoint the admin entered: self-hosted endpoints use at-start detection. */
export function maxSttLanguagesForTargetUri(targetUri: string): number {
  return !targetUri || isAzureCloudUrl(targetUri)
    ? MAX_STT_LANGUAGES
    : MAX_AT_START_STT_LANGUAGES;
}

/** Splits comma-separated locale input into trimmed entries. */
export function parseSttLanguages(value: string): string[] {
  return value
    .split(",")
    .map((lang) => lang.trim())
    .filter(Boolean);
}

/** Renders stored stt_languages config as the form's comma-separated input value. */
export function sttLanguagesToInput(raw: JsonValue | undefined): string {
  return Array.isArray(raw)
    ? raw.filter((v): v is string => typeof v === "string").join(", ")
    : "";
}

/** Maps card-level model IDs to actual API model IDs. IDs absent from this map are used as-is. */
export const MODEL_ID_MAP: Record<string, string> = {
  whisper: "whisper-1",
};

/** Resolves a card-level model ID to the API model ID expected by the backend. */
export function resolveModelId(cardId: string): string {
  return MODEL_ID_MAP[cardId] ?? cardId;
}

// Message keys, not copy — the literal union keeps `t()` statically checked.
export type VoiceModelSubtitleKey =
  | "models.whisper.subtitle"
  | "models.azureSpeechStt.subtitle"
  | "models.elevenlabsStt.subtitle"
  | "models.zoomScribe.subtitle"
  | "models.tts1.subtitle"
  | "models.tts1Hd.subtitle"
  | "models.azureSpeechTts.subtitle"
  | "models.elevenlabsTts.subtitle";

/** A voice model that can be the default for speech to text or text to speech. */
export interface VoiceModelOption {
  /** The id the activate endpoint takes (see `resolveModelId`). */
  id: string;
  /** Model name — a proper noun, so it is not translated. */
  label: string;
  /** Message key under `admin.voice`. */
  subtitleKey: VoiceModelSubtitleKey;
  providerType: string;
}

/** The models each mode offers, in display order. */
export const VOICE_MODELS: Record<ProviderMode, VoiceModelOption[]> = {
  stt: [
    {
      id: "whisper",
      label: "Whisper",
      subtitleKey: "models.whisper.subtitle",
      providerType: "openai",
    },
    {
      id: "azure-speech-stt",
      label: "Azure Speech",
      subtitleKey: "models.azureSpeechStt.subtitle",
      providerType: "azure",
    },
    {
      id: "elevenlabs-stt",
      label: "ElevenAPI",
      subtitleKey: "models.elevenlabsStt.subtitle",
      providerType: "elevenlabs",
    },
    {
      id: "scribe-live",
      label: "Zoom Scribe",
      subtitleKey: "models.zoomScribe.subtitle",
      providerType: "zoom",
    },
  ],
  tts: [
    {
      id: "tts-1",
      label: "TTS-1",
      subtitleKey: "models.tts1.subtitle",
      providerType: "openai",
    },
    {
      id: "tts-1-hd",
      label: "TTS-1 HD",
      subtitleKey: "models.tts1Hd.subtitle",
      providerType: "openai",
    },
    {
      id: "azure-speech-tts",
      label: "Azure Speech",
      subtitleKey: "models.azureSpeechTts.subtitle",
      providerType: "azure",
    },
    {
      id: "elevenlabs-tts",
      label: "ElevenAPI",
      subtitleKey: "models.elevenlabsTts.subtitle",
      providerType: "elevenlabs",
    },
  ],
};

/** Voice provider types, in the order the AI Providers page lists them. */
export const VOICE_PROVIDER_TYPES = [
  "openai",
  "azure",
  "elevenlabs",
  "zoom",
] as const;

/** Whether a provider type offers any model for `mode`. */
export function voiceProviderSupports(
  providerType: string,
  mode: ProviderMode
): boolean {
  return VOICE_MODELS[mode].some(
    (model) => model.providerType === providerType
  );
}
