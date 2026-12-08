import type { ImageGenerationProviderModel } from "@/lib/imageGeneration/types";

/** Whether the provider's image model is selected: its row is an image model
 *  and visible. */
export function isSelectedImageModel(
  model: ImageGenerationProviderModel
): boolean {
  return model.supports_image_generation && model.is_enabled;
}
