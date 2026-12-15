import { ScopedMutator } from "swr";
import { toast } from "@opal/layouts";
import { SWR_KEYS } from "@/lib/swr-keys";
import { setDefaultLlmModel } from "@/lib/languageModels/svc";

const PERSONA_PROVIDER_ENDPOINT_PATTERN =
  /^\/api\/llm\/persona\/\d+\/providers$/;
const ADMIN_PROVIDER_ENDPOINT_PATTERN = /^\/api\/admin\/llm\/provider\/\d+$/;
export async function refreshLlmProviderCaches(
  mutate: ScopedMutator
): Promise<void> {
  await Promise.all([
    mutate(SWR_KEYS.adminLlmProvidersPaged),
    mutate(SWR_KEYS.adminLlmProvidersWithImageModels),
    mutate(SWR_KEYS.imageGenLlmProviders),
    mutate(SWR_KEYS.llmProviders),
    mutate(SWR_KEYS.llmRouterModels),
    // The voice defaults are models of these providers: the chat's mic and
    // read-aloud buttons follow whether one is set.
    mutate(SWR_KEYS.voiceStatus),
    mutate(
      (key) =>
        typeof key === "string" &&
        (PERSONA_PROVIDER_ENDPOINT_PATTERN.test(key) ||
          ADMIN_PROVIDER_ENDPOINT_PATTERN.test(key))
    ),
  ]);
}

export async function setDefaultLlmModelAndRefresh(
  providerId: number,
  modelName: string,
  mutate: ScopedMutator
): Promise<void> {
  try {
    await setDefaultLlmModel(providerId, modelName);
    await refreshLlmProviderCaches(mutate);
  } catch (e) {
    const message = e instanceof Error ? e.message : "Unknown error";
    toast.error(`Failed to set default model: ${message}`);
  }
}
