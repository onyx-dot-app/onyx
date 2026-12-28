import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useAdminLanguageModelsWithImageModels } from "@/lib/languageModels/hooks";
import type {
  ImageGenerationLLMProvider,
  ImageGenerationProviderModel,
} from "@/lib/imageGeneration/types";

/** Each connected LLM provider with the image models it can serve. */
export function useImageGenerationProviders() {
  const { data, error, mutate } = useSWR<ImageGenerationLLMProvider[]>(
    SWR_KEYS.imageGenLlmProviders,
    errorHandlingFetcher
  );
  return { providers: data, error, refetch: mutate };
}

/**
 * The image models a provider can serve: a saved provider's, with their
 * rows' selection, or the catalog's for a provider type that is not saved
 * yet. `undefined` while loading.
 */
export function useProviderImageModels(
  llmProviderId: number | undefined,
  providerType: string
): ImageGenerationProviderModel[] | undefined {
  const { providers } = useImageGenerationProviders();
  const { data: catalog } = useSWR<ImageGenerationProviderModel[]>(
    llmProviderId == null ? SWR_KEYS.imageGenCatalog(providerType) : null,
    errorHandlingFetcher
  );
  if (llmProviderId == null) return catalog;
  if (!providers) return undefined;
  return (
    providers.find((p) => p.llm_provider_id === llmProviderId)?.models ?? []
  );
}

/** Whether any provider has a selected image model. True while loading, so
 *  a section that depends on it does not flash disabled. */
export function useHasSelectedImageModels(): boolean {
  const { llmProviders } = useAdminLanguageModelsWithImageModels();
  return (
    llmProviders === undefined ||
    llmProviders.some((provider) =>
      provider.model_configurations.some(
        (model) => model.is_enabled && model.supports_image_generation === true
      )
    )
  );
}
