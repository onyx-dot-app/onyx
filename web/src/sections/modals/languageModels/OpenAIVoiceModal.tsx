"use client";

import {
  LLMProviderName,
  type LLMProviderFormProps,
} from "@/lib/languageModels/types";
import VoiceProviderModal from "@/sections/modals/languageModels/VoiceProviderModal";

/** OpenAI's voice provider (Whisper & TTS), apart from its chat provider. */
export default function OpenAIVoiceModal(props: LLMProviderFormProps) {
  return (
    <VoiceProviderModal {...props} providerName={LLMProviderName.OPENAI} />
  );
}
