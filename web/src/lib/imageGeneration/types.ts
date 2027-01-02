/** An image model an LLM provider can serve. Selected, like every model,
 *  when its row is visible. */
export interface ImageGenerationProviderModel {
  name: string;
  /** The admin's name for the model; null shows its suggested name. */
  display_name: string | null;
  /** The model behind an aliased deployment (Azure). */
  base_model?: string | null;
  /** The suggested name, shown while `display_name` is null. */
  starter_display_name?: string | null;
  is_recommended: boolean;
  /** The saved row, or null for a model with no row yet. */
  model_configuration_id: number | null;
  /** The row's selection. False with no row. */
  is_enabled: boolean;
  /** The row was saved as an image model. */
  supports_image_generation: boolean;
}

/** An LLM provider with the image models it can serve. */
export interface ImageGenerationLLMProvider {
  llm_provider_id: number;
  llm_provider_name: string | null;
  provider: string;
  is_public: boolean;
  models: ImageGenerationProviderModel[];
}
