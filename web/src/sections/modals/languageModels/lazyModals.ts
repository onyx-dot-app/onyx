"use client";

import { createElement, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "@opal/layouts";
import type { LLMProviderFormProps } from "@/lib/languageModels/types";

// The provider table names a modal for each provider, and every model icon
// reads that table. The modals load apart from it, so that a page which shows
// an icon does not download them.
type ProviderModals =
  typeof import("@/sections/modals/languageModels/providerModals");

let loadedModals: ProviderModals | null = null;

async function loadModals(): Promise<ProviderModals> {
  loadedModals =
    await import("@/sections/modals/languageModels/providerModals");
  return loadedModals;
}

/**
 * Downloads the modals ahead of a click. A page that can open one calls this
 * when it mounts, so the modal opens at once.
 */
export function preloadProviderModals(): void {
  // A failed download is not final: opening a modal tries again.
  loadModals().catch(() => {});
}

function lazyModal(name: keyof ProviderModals) {
  // Not `next/dynamic`: it shows an empty fallback for 300 ms also when the
  // module is loaded, and a failed download replaces the whole page.
  return function ProviderModal(props: LLMProviderFormProps) {
    const { onOpenChange } = props;
    const t = useTranslations("admin.languageModels");
    const [modals, setModals] = useState(loadedModals);
    useEffect(() => {
      if (modals) return;
      let closed = false;
      loadModals().then(
        (loaded) => {
          if (!closed) setModals(loaded);
        },
        (error: unknown) => {
          if (closed) return;
          toast.error(
            t("toasts.providerLoadFailed", {
              message:
                error instanceof Error
                  ? error.message
                  : t("toasts.unknownError"),
            })
          );
          onOpenChange?.(false);
        }
      );
      return () => {
        closed = true;
      };
    }, [modals, onOpenChange, t]);
    return modals && createElement(modals[name], props);
  };
}

export const OpenAIModal = lazyModal("OpenAIModal");
export const TypeSafeModal = lazyModal("TypeSafeModal");
export const ZoomModal = lazyModal("ZoomModal");
export const OpenAIVoiceModal = lazyModal("OpenAIVoiceModal");
export const AzureSpeechModal = lazyModal("AzureSpeechModal");
export const ElevenLabsModal = lazyModal("ElevenLabsModal");
export const AnthropicModal = lazyModal("AnthropicModal");
export const OllamaModal = lazyModal("OllamaModal");
export const AzureModal = lazyModal("AzureModal");
export const BedrockModal = lazyModal("BedrockModal");
export const VertexAIModal = lazyModal("VertexAIModal");
export const OpenRouterModal = lazyModal("OpenRouterModal");
export const CustomModal = lazyModal("CustomModal");
export const LMStudioModal = lazyModal("LMStudioModal");
export const LiteLLMProxyModal = lazyModal("LiteLLMProxyModal");
export const BifrostModal = lazyModal("BifrostModal");
export const OpenAICompatibleModal = lazyModal("OpenAICompatibleModal");
export const NebiusTokenfactoryModal = lazyModal("NebiusTokenfactoryModal");
export const PortkeyModal = lazyModal("PortkeyModal");
export const VercelAIGatewayModal = lazyModal("VercelAIGatewayModal");
export const TrueFoundryModal = lazyModal("TrueFoundryModal");
export const OpenAIDecisionModal = lazyModal("OpenAIDecisionModal");
export const OpenRouterDecisionModal = lazyModal("OpenRouterDecisionModal");
export const VercelAIGatewayDecisionModal = lazyModal(
  "VercelAIGatewayDecisionModal"
);
export const ZoomDecisionModal = lazyModal("ZoomDecisionModal");
