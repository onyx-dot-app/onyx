"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { InputHorizontal, toast } from "@opal/layouts";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import {
  useAdminLanguageModels,
  useAdminLanguageModelsWithImageModels,
} from "@/lib/languageModels/hooks";
import { updateDefaults } from "@/lib/languageModels/svc";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { choiceToDefault } from "@/sections/modals/languageModels/defaults";
import type { ModelCapability } from "@/lib/languageModels/capabilities";

const STT_CAPABILITIES: readonly ModelCapability[] = ["stt"];
const TTS_CAPABILITIES: readonly ModelCapability[] = ["tts"];

export interface DefaultVoiceModelSettingProps {
  /** Speech to text or text to speech. */
  direction: "stt" | "tts";
}

/**
 * The Speech to Text Model or Text to Speech Model row: the selected voice
 * models of every provider, and "No Default", which turns the direction off.
 */
export function DefaultVoiceModelSetting({
  direction: role,
}: DefaultVoiceModelSettingProps) {
  const t = useTranslations("admin.voice.defaultModels");
  const { mutate } = useSWRConfig();
  const { defaultStt, defaultTts } = useAdminLanguageModels();
  // The full listing: a voice model can sit past the paged listing's page.
  const { llmProviders, error } = useAdminLanguageModelsWithImageModels();
  const current = role === "stt" ? defaultStt : defaultTts;
  const providers = llmProviders ?? [];
  const value =
    (current &&
      providers
        .find((provider) => provider.id === current.provider_id)
        ?.model_configurations.find(
          (model) => model.name === current.model_name
        )?.id) ??
    null;

  async function handleChange(modelConfigurationId: number | null) {
    try {
      await updateDefaults({
        [role]:
          modelConfigurationId === null
            ? null
            : choiceToDefault(providers, modelConfigurationId),
      });
    } catch (e) {
      toast.error(e instanceof Error && e.message ? e.message : t("error"));
    } finally {
      await refreshLlmProviderCaches(mutate);
    }
  }

  return (
    <InputHorizontal
      title={t(`${role}.title`)}
      description={t(`${role}.description`)}
      center
      withLabel
      fillInput
    >
      <SimpleModelSelector
        nullable
        aria-label={t(`${role}.title`)}
        capabilities={role === "stt" ? STT_CAPABILITIES : TTS_CAPABILITIES}
        providers={providers}
        value={value}
        onChange={(modelConfigurationId) => handleChange(modelConfigurationId)}
        globalDefault={{ label: t(`${role}.noDefault.label`) }}
        isError={error ? true : undefined}
      />
    </InputHorizontal>
  );
}
