import type { LlmManager } from "@/lib/hooks";
import type { PendingTurnSettings } from "@/lib/chat/types";

/**
 * The settings of a message that waits for the running response: the model
 * and temperature that the composer has selected.
 */
export function composerTurnSettings({
  currentLlm,
  hasTemperatureOverride,
  temperature,
}: Pick<
  LlmManager,
  "currentLlm" | "hasTemperatureOverride" | "temperature"
>): PendingTurnSettings {
  return {
    llmOverride: {
      model_provider: currentLlm.name,
      model_version: currentLlm.modelName,
      model_configuration_id: currentLlm.modelConfigurationId ?? null,
      temperature: hasTemperatureOverride ? temperature : undefined,
    },
  };
}
