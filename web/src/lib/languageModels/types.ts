import type { JsonValue } from "@/lib/json";
import type { OnboardingActions } from "@/lib/onboarding/types";
import type { ModelCapability } from "@/lib/languageModels/capabilities";
import type { LLMProviderConfiguredSource } from "@/lib/analytics/utils";
import type { FunctionComponent } from "react";
import type { IconFunctionComponent, IconProps } from "@opal/types";

/**
 * Per-session reasoning-effort override. Mirrors the backend ReasoningEffort
 * enum minus "auto", since no override (null) already means auto.
 */
export type ReasoningEffortOverride =
  | "off"
  | "low"
  | "medium"
  | "high"
  | "xhigh";

export interface ModelConfiguration {
  id?: number;
  name: string;
  /** The model behind an aliased deployment (Azure). Null means the name is
   *  the model. */
  base_model?: string | null;
  is_enabled: boolean;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
  /** Onyx's model catalog knows the model, so its capabilities come from
   *  the catalog and saved values for them have no effect. */
  capabilities_from_catalog?: boolean;
  supports_chat?: boolean;
  supports_decisions?: boolean;
  /** Connected for image generation. Only listings that ask for image
   *  models (`include_image_gen`) carry image-only rows. */
  supports_image_generation?: boolean;
  /** Speech to text and text to speech. Only admin listings carry voice
   *  models; they never serve chat. */
  supports_stt?: boolean;
  supports_tts?: boolean;
  /**
   * Effort levels this model tells apart, ascending, as resolved by the
   * backend that builds the request. Absent from an older backend, in which
   * case the picker falls back to the levels every reasoning model supports.
   */
  supported_reasoning_efforts?: ReasoningEffortOverride[];
  /** What the admin permits or defaults, distinct from
   *  supported_reasoning_efforts (what the model can do). Null means unset. */
  reasoning_effort_max?: ReasoningEffortOverride | null;
  reasoning_effort_default?: ReasoningEffortOverride | null;
  temperature_default?: number | null;
  /** Display-only metadata surfaced in the model picker (Nebius TokenFactory). */
  quantization?: string | null;
  country_code?: string | null;
  requests_per_minute?: number | null;
  supported_features?: string[];
  /** True when this is the provider's recommended default model. */
  is_recommended_default?: boolean;
  /** Virtual entry that delegates model selection to a routing layer
   *  (openrouter/auto, a Portkey config) rather than naming a model. */
  is_router?: boolean;
  /** The admin's name for the model; null shows its suggested name. Render a
   *  model's title with `modelTitle`. */
  display_name?: string | null;
  /** The suggested name (curated, else built from the id), shown while
   *  `display_name` is null. The API computes it; it is never saved. */
  starter_display_name?: string | null;
  vendor?: string;
  version?: string;
  region?: string;
}

export enum LLMProviderName {
  TYPESAFE = "typesafe",
  ZOOM_AI = "zoom_ai",
  AZURE_SPEECH = "azure_speech",
  ELEVENLABS = "elevenlabs",
  OPENAI = "openai",
  ANTHROPIC = "anthropic",
  OLLAMA_CHAT = "ollama_chat",
  LM_STUDIO = "lm_studio",
  AZURE = "azure",
  OPENROUTER = "openrouter",
  VERTEX_AI = "vertex_ai",
  BEDROCK = "bedrock",
  LITELLM = "litellm",
  LITELLM_PROXY = "litellm_proxy",
  BIFROST = "bifrost",
  OPENAI_COMPATIBLE = "openai_compatible",
  NEBIUS_TOKENFACTORY = "nebius_tokenfactory",
  PORTKEY = "portkey",
  VERCEL_AI_GATEWAY = "vercel_ai_gateway",
  TRUEFOUNDRY = "truefoundry",
  CUSTOM = "custom",
}

export type PortkeyApiMode = "chat_completions" | "responses" | "messages";

export type BifrostApiMode = "chat_completions" | "responses";

export interface SimpleKnownModel {
  name: string;
  display_name: string | null;
}

export interface WellKnownLLMProviderDescriptor {
  name: string;
  known_models: ModelConfiguration[];
  recommended_default_model: SimpleKnownModel | null;
}

export interface LLMModelDescriptor {
  modelName: string;
  provider: string;
  maxTokens: number;
}

/** A provider's voice settings: the default voice, the spoken language(s)
 *  and provider-specific keys such as Azure's `speech_region`. Never holds
 *  credentials. */
export interface VoiceConfig {
  [key: string]: JsonValue | undefined;
  default_voice?: string;
  language?: string;
  stt_languages?: string[];
}

/** The one AI Providers section a provider row serves. A chat row holds
 *  chat, vision and image models; a decision row only decision models; a
 *  voice row only speech-to-text and text-to-speech models. */
export type LLMProviderPurpose = "chat" | "decision" | "voice";

export interface LLMProviderView {
  id: number;
  /** Absent from an older backend, where every row reads as chat. */
  purpose?: LLMProviderPurpose;
  name: string | null;
  provider: string;
  api_key: string | null;
  /** A fixed placeholder when a secret (Zoom) is stored, else null. */
  api_secret?: string | null;
  voice_config?: VoiceConfig | null;
  api_base: string | null;
  api_version: string | null;
  custom_config: { [key: string]: string } | null;
  is_public: boolean;
  is_auto_mode: boolean;
  groups: number[];
  personas: number[];
  deployment_name: string | null;
  /** The deployment is an image model's, so image calls use it. */
  deployment_serves_images?: boolean;
  model_configurations: ModelConfiguration[];
  /** Set when the listing was asked to page models: the first unloaded
   *  offset, or null when every model is included. */
  next_model_configuration_offset?: number | null;
}

export interface VisionProvider extends LLMProviderView {
  vision_models: string[];
}

export interface LLMProviderDescriptor {
  id: number;
  name: string | null;
  provider: string;
  provider_display_name: string;
  model_configurations: ModelConfiguration[];
  /** First stored model the listing left out, for `ModelPaging` to continue
   *  from. Null when every model is loaded, absent from an older backend. */
  next_model_configuration_offset?: number | null;
}

/** One page of a provider's models past what the listing returned. */
export interface ModelConfigurationPage {
  model_configurations: ModelConfiguration[];
  /** Null at the end of the list, or of the matches for a name search. */
  next_offset: number | null;
}

/** Pulls in the models the listing left out: a provider past the server's
 *  page size arrives truncated, so the picker loads the next page on scroll
 *  and searches the unloaded rest on the server, into the shared list. */
export interface ModelPaging {
  hasMore: boolean;
  isLoading: boolean;
  /** Loads the next page of the first listed provider that still has
   *  unloaded models, in the order given (any provider when omitted).
   *  Resolves false when no listed provider has unloaded models. */
  loadMore: (providerIds?: number[]) => Promise<boolean>;
  /** Fetches the first window of server matches for every provider with
   *  unloaded models. Resolves false when a page load was in flight and the
   *  search was skipped, so the caller can retry once that load settles. */
  search: (query: string) => Promise<boolean>;
  /** The last search left matches on the server. */
  searchHasMore: boolean;
  /** Fetches the next window of the last search's matches. */
  loadMoreSearch: () => Promise<void>;
}

export interface OllamaModelResponse {
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
}

export interface OpenRouterModelResponse {
  supports_chat?: boolean;
  supports_decisions?: boolean;
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  is_router: boolean;
}

export interface BedrockModelResponse {
  name: string;
  display_name: string;
  max_input_tokens: number;
  supports_image_input: boolean;
}

export interface LMStudioModelResponse {
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
}

export interface DefaultModel {
  provider_id: number;
  model_name: string;
}

export interface LLMProviderResponse<T> {
  providers: T[];
  default_text: DefaultModel | null;
  default_vision: DefaultModel | null;
  default_search_selection: DefaultModel | null;
  default_auto_approval?: DefaultModel | null;
  default_chat_naming: DefaultModel | null;
  default_stt?: DefaultModel | null;
  default_tts?: DefaultModel | null;
  default_memory_dreaming: DefaultModel | null;
  /** Sent by the admin listing with `include_image_gen`. */
  default_image_generation?: DefaultModel | null;
}

export type LLMModalVariant = "onboarding" | "llm-configuration";

export interface LLMProviderFormProps {
  variant?: LLMModalVariant;
  existingLlmProvider?: LLMProviderView;
  shouldMarkAsDefault?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Called after successful provider creation/update. */
  onSuccess?: () => void | Promise<void>;
  /** Overrides the analytics source derived from the variant. */
  analyticsSource?: LLMProviderConfiguredSource;

  // Onboarding-specific (only when variant === "onboarding")
  onboardingActions?: OnboardingActions;
}

export interface BedrockFetchParams {
  aws_region_name: string;
  aws_access_key_id?: string;
  aws_secret_access_key?: string;
  aws_bearer_token_bedrock?: string;
  aws_role_name?: string;
  aws_external_id?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface OllamaFetchParams {
  api_base?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface OpenRouterFetchParams {
  api_base?: string;
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface LiteLLMProxyFetchParams {
  api_base?: string;
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface LiteLLMProxyModelResponse {
  provider_name: string;
  model_name: string;
  litellm_params_model: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
}

export interface BifrostFetchParams {
  api_base?: string;
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface BifrostModelResponse {
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
}

export interface OpenAICompatibleFetchParams {
  api_base?: string;
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface OpenAICompatibleModelResponse {
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
  base_model?: string | null;
  /** An image generation model, for opt-in image generation, not chat. */
  supports_image_generation?: boolean;
}

export interface NebiusTokenfactoryFetchParams {
  api_base?: string;
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface NebiusTokenfactoryModelResponse {
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
  quantization: string | null;
  country_code: string | null;
  requests_per_minute: number | null;
  supported_features: string[];
}

export interface PortkeyFetchParams {
  api_base?: string;
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface PortkeyModelResponse {
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
}

export interface VercelAIGatewayFetchParams {
  api_base?: string;
  api_key?: string;
  provider_id?: number;
  signal?: AbortSignal;
}

export interface VercelAIGatewayModelResponse {
  supports_chat?: boolean;
  supports_decisions?: boolean;
  name: string;
  display_name: string;
  max_input_tokens: number | null;
  supports_image_input: boolean;
  supports_reasoning: boolean;
}

export interface VertexAIFetchParams {
  model_configurations?: ModelConfiguration[];
}

export interface LMStudioFetchParams {
  api_base?: string;
  api_key?: string;
  api_key_changed?: boolean;
  provider_id?: number;
  signal?: AbortSignal;
}

export type FetchModelsParams =
  | BedrockFetchParams
  | OllamaFetchParams
  | OpenRouterFetchParams
  | LiteLLMProxyFetchParams
  | BifrostFetchParams
  | OpenAICompatibleFetchParams
  | VertexAIFetchParams
  | LMStudioFetchParams;

export type ModelOptionProvider = Pick<
  LLMProviderDescriptor,
  "id" | "name" | "provider" | "model_configurations"
>;

export interface LLMOption {
  name: string;
  provider: string;
  /** Owning provider row, for paging that provider's remaining models. */
  providerId?: number;
  providerDisplayName: string;
  modelName: string;
  modelConfigurationId?: number | null;
  displayName: string;
  description?: string;
  vendor: string | null;
  maxInputTokens?: number | null;
  region?: string | null;
  version?: string | null;
  supportsReasoning?: boolean;
  /** See ModelConfiguration.supported_reasoning_efforts. */
  supportedReasoningEfforts?: ReasoningEffortOverride[];
  /** See ModelConfiguration.reasoning_effort_max. */
  reasoningEffortMax?: ReasoningEffortOverride | null;
  reasoningEffortDefault?: ReasoningEffortOverride | null;
  temperatureDefault?: number | null;
  supportsImageInput?: boolean;
  /** See ModelConfiguration.is_router. */
  isRouter?: boolean;
  /** Synthesized picker item for model routing; selects the backing router. */
  isAuto?: boolean;
}

export interface LLMOptionGroup {
  key: string;
  displayName: string;
  options: LLMOption[];
  Icon: FunctionComponent<IconProps>;
}

/**
 * What a model can do, for a list that offers only some models: chat, chat
 * with image input (vision), decisions, or image generation.
 */
export interface FilterModelConfigurationsOptions {
  /** Keep models with any of these capabilities. Defaults to chat models. */
  capabilities?: readonly ModelCapability[];
  /** A configuration id kept regardless: the current value stays listed. */
  keep?: number | null;
}

export interface CustomProviderOption {
  value: string;
  label: string;
}

/** Whether Onyx's model catalog sets a model's capabilities, and its image
 *  input value (null when the catalog does not know the model). */
export interface CatalogModelCapabilities {
  model_name: string;
  capabilities_from_catalog: boolean;
  supports_image_input: boolean | null;
}

export interface DefaultLlmReference {
  /**
   * The provider row this default belongs to. `llm_provider.name` carries no
   * unique constraint and is nullable, so it can neither identify a provider
   * nor be relied on to exist. Always key off this.
   */
  providerId: number;
  modelName: string;
}

export interface LlmDefaults {
  /** Raw provider list, passed through from `useLanguageModels`. */
  llmProviders: LLMProviderDescriptor[] | undefined;
  /** True iff any provider exposes at least one enabled model. */
  hasAnyLlm: boolean;
  /** True iff any provider exposes an enabled model with `supports_image_input`. */
  hasAnyVisionLlm: boolean;
  /**
   * The admin-configured default text model as `{ providerId, modelName }`.
   * The backend stores `default_text` as `{ provider_id, model_name }`; this
   * hook only confirms the provider is still in the list.
   */
  defaultLlm: DefaultLlmReference | null;
  /**
   * The admin-configured default *vision* model, in the same shape as
   * `defaultLlm`. Used by indexing-time captioning and any other vision-only
   * feature.
   */
  defaultVision: DefaultLlmReference | null;
  isLoading: boolean;
}

/**
 * Admin-set negotiated rate for one model configuration, overriding the
 * built-in price book. Rates are USD per MILLION tokens.
 */
export interface CostOverride {
  model_configuration_id: number;
  /** The model's API name. */
  model_name: string;
  /** The name to show (custom, then display, then API name). */
  model_display_name: string;
  llm_provider_id: number;
  /** The provider's own name; null when unnamed. */
  llm_provider_name: string | null;
  /** Provider type, e.g. "openai". */
  provider: string;
  input_cost_per_mtok: number;
  output_cost_per_mtok: number;
  cache_read_cost_per_mtok: number | null; // null = bill cache at the input rate
  updated_at: string | null;
}

/** PUT body: an override's rates. */
export interface CostOverrideRates {
  input_cost_per_mtok: number;
  output_cost_per_mtok: number;
  cache_read_cost_per_mtok: number | null;
}

/** POST body: a new override for a model configuration that has none. */
export interface CostOverrideCreate extends CostOverrideRates {
  model_configuration_id: number;
}

/** PUT body: new rates, and optionally another model to move the override to. */
export interface CostOverrideUpdate extends CostOverrideRates {
  model_configuration_id?: number;
}

/**
 * A provider whose names are copy rather than brand names. Its names come from
 * `admin.languageModels.providers.<key>`; show them with `useProviderNames`.
 */
export type ProviderCopyKey = "custom" | "openAICompatible";

export interface ProviderEntry {
  decisionOnly?: boolean;
  /** Serves only speech to text and text to speech, never chat. */
  voiceOnly?: boolean;
  icon: IconFunctionComponent;
  /** A brand name, or the provider key when `copyKey` holds its names. */
  productName: string;
  /** A brand name, or the provider key when `copyKey` holds its names. */
  companyName: string;
  /** The product name in the Voice group of AI Providers, when the provider
   *  also serves chat or decisions under another name. */
  voiceProductName?: string;
  /** The product name in the Decisions group of AI Providers, when the
   *  provider also serves chat or voice under another name. */
  decisionProductName?: string;
  copyKey?: ProviderCopyKey;
  /** Links and options for the provider's voice settings. */
  voice?: VoiceSettingsEntry;
  /** The section of the type's one provider that holds all of its models
   *  (chat, decision and voice), for a type that serves several. Its Modal
   *  lists them all. Mirrors the backend's `_MERGED_HOME_PURPOSE`. */
  mergedPurpose?: LLMProviderPurpose;
  /** The modal of the type's main section: chat, or its only section. */
  Modal: React.ComponentType<LLMProviderFormProps>;
  /** The modal of a decision row, when the type serves decisions besides
   *  its main section. */
  DecisionModal?: React.ComponentType<LLMProviderFormProps>;
  /** The modal of a voice row, when the type serves voice besides its main
   *  section. */
  VoiceModal?: React.ComponentType<LLMProviderFormProps>;
}

/** Links and options for a provider's voice settings fields. */
export interface VoiceSettingsEntry {
  /** Link to the provider's API key (and secret) page. */
  apiKeyUrl: string;
  /** Link to the provider's general documentation. */
  docsUrl: string;
  /** Link to the provider's voice reference, shown under the Voice field. */
  voiceDocsUrl?: { url: string; label: string };
  /** Set if the provider takes a list of spoken languages (Azure). */
  sttLanguages?: { docsUrl: string };
  /** Single-select spoken language options (Zoom). */
  sttLanguageOptions?: string[];
}
