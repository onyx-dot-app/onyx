"use client";

import {
  LLMProviderName,
  type LLMProviderFormProps,
} from "@/lib/languageModels/types";
import DecisionProviderModal from "@/sections/modals/languageModels/DecisionProviderModal";

// The decision provider modal of each type that serves decisions besides
// another section. TypeSafe serves only decisions (TypeSafeModal).

export function OpenAIDecisionModal(props: LLMProviderFormProps) {
  return (
    <DecisionProviderModal {...props} providerName={LLMProviderName.OPENAI} />
  );
}

export function OpenRouterDecisionModal(props: LLMProviderFormProps) {
  return (
    <DecisionProviderModal
      {...props}
      providerName={LLMProviderName.OPENROUTER}
    />
  );
}

export function VercelAIGatewayDecisionModal(props: LLMProviderFormProps) {
  return (
    <DecisionProviderModal
      {...props}
      providerName={LLMProviderName.VERCEL_AI_GATEWAY}
    />
  );
}

export function ZoomDecisionModal(props: LLMProviderFormProps) {
  return (
    <DecisionProviderModal {...props} providerName={LLMProviderName.ZOOM_AI} />
  );
}
