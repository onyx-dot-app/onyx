"use client";

import {
  LLMProviderName,
  type LLMProviderFormProps,
} from "@/lib/languageModels/types";
import VoiceProviderModal from "@/sections/modals/languageModels/VoiceProviderModal";

export default function ElevenLabsModal(props: LLMProviderFormProps) {
  return (
    <VoiceProviderModal {...props} providerName={LLMProviderName.ELEVENLABS} />
  );
}
