"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { SvgSlash } from "@opal/icons";
import { toast } from "@opal/layouts";
import { markdown } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { DefaultModelRow } from "@/lib/languageModels/components";
import type { ModelCapability } from "@/lib/languageModels/capabilities";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { useAdminLanguageModelsWithImageModels } from "@/lib/languageModels/hooks";
import { filterModelConfigurations } from "@/lib/languageModels/options";
import { updateDefaults } from "@/lib/languageModels/svc";
import type { DefaultModel } from "@/lib/languageModels/types";

const IMAGE_CAPABILITIES: readonly ModelCapability[] = ["image"];

/**
 * The Image Model row: the selected image models, by provider, and
 * "No Default", which turns image generation off.
 */
export function DefaultImageModelSetting() {
  const t = useTranslations("admin.languageModels.imageGeneration");
  const tModels = useTranslations("admin.languageModels");
  const { mutate } = useSWRConfig();
  const { llmProviders, defaultImageGeneration, error } =
    useAdminLanguageModelsWithImageModels();

  const value =
    llmProviders
      ?.find((provider) => provider.id === defaultImageGeneration?.provider_id)
      ?.model_configurations.find(
        (model) => model.name === defaultImageGeneration?.model_name
      )?.id ?? null;
  // Selected image models, and the default even if it is not selected.
  const providers = llmProviders
    ? filterModelConfigurations(llmProviders, {
        keep: value,
        capabilities: IMAGE_CAPABILITIES,
      })
    : [];

  async function handleChange(modelConfigurationId: number | null) {
    let change: DefaultModel | null = null;
    if (modelConfigurationId !== null) {
      const provider = providers.find((p) =>
        p.model_configurations.some((m) => m.id === modelConfigurationId)
      );
      const model = provider?.model_configurations.find(
        (m) => m.id === modelConfigurationId
      );
      if (!provider || !model) return;
      change = { provider_id: provider.id, model_name: model.name };
    }
    try {
      await updateDefaults({ image_generation: change });
    } catch (e) {
      toast.error(
        e instanceof Error && e.message ? e.message : t("defaultModel.error")
      );
    }
    await refreshLlmProviderCaches(mutate);
  }

  return (
    <DefaultModelRow
      nullable
      title={t("defaultModel.title")}
      description={t("defaultModel.description")}
      loading={llmProviders === undefined && !error}
      unavailable={
        llmProviders !== undefined && providers.length === 0
          ? markdown(
              tModels("sections.imageGeneration.empty", {
                url: ADMIN_ROUTES.AI_PROVIDERS.path,
              })
            )
          : undefined
      }
      capabilities={IMAGE_CAPABILITIES}
      providers={providers}
      value={value}
      onChange={(modelConfigurationId) => handleChange(modelConfigurationId)}
      globalDefault={{
        icon: SvgSlash,
        label: t("defaultModel.noDefault.label"),
      }}
      isError={error ? true : undefined}
    />
  );
}
