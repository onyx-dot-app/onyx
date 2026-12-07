import type { JsonValue } from "@/lib/json";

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
