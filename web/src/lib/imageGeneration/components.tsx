"use client";

import { useTranslations } from "next-intl";
import { SvgSlash } from "@opal/icons";
import { InputHorizontal, toast } from "@opal/layouts";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import type { ModelCapability } from "@/lib/languageModels/capabilities";
import { useAdminLanguageModelsWithImageModels } from "@/lib/languageModels/hooks";
import { useImageGenerationConfigs } from "@/lib/imageGeneration/hooks";
import {
  setDefaultImageGenerationConfig,
  unsetDefaultImageGenerationConfig,
} from "@/lib/imageGeneration/svc";

const IMAGE_CAPABILITIES: readonly ModelCapability[] = ["image"];
/**
 * The Image Model row: the connected image models, by
 * provider, and "No Default", which turns image generation off.
 */
export function DefaultImageModelSetting() {
  const t = useTranslations("admin.languageModels.imageGeneration");
  const {
    configs,
    defaultConfig,
    error: configsError,
    refetch,
  } = useImageGenerationConfigs();
  const { llmProviders, error } = useAdminLanguageModelsWithImageModels();

  async function handleChange(modelConfigurationId: number | null) {
    try {
      if (modelConfigurationId === null) {
        // A clear can run queued behind a pick, so read the default now
        // rather than the one this render saw.
        const latest = await refetch();
        const current = latest?.find((config) => config.is_default);
        if (current) {
          await unsetDefaultImageGenerationConfig(current.image_provider_id);
        }
      } else {
        const config = configs?.find(
          (c) => c.model_configuration_id === modelConfigurationId
        );
        if (config) {
          await setDefaultImageGenerationConfig(config.image_provider_id);
        }
      }
      await refetch();
    } catch (e) {
      toast.error(
        e instanceof Error && e.message ? e.message : t("defaultModel.error")
      );
    }
  }

  return (
    <InputHorizontal
      title={t("defaultModel.title")}
      description={t("defaultModel.description")}
      center
      withLabel
      fillInput
    >
      <SimpleModelSelector
        nullable
        capabilities={IMAGE_CAPABILITIES}
        providers={llmProviders ?? []}
        value={defaultConfig?.model_configuration_id ?? null}
        onChange={(modelConfigurationId) => handleChange(modelConfigurationId)}
        globalDefault={{
          icon: SvgSlash,
          label: t("defaultModel.noDefault.label"),
        }}
        isError={error || configsError ? true : undefined}
        // Nothing set up: disabled, like its section. Also while the configs
        // load: a pick needs its config to save.
        disabled={!configs || configs.length === 0}
      />
    </InputHorizontal>
  );
}
