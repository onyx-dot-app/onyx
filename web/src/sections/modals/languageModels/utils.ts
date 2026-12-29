import {
  LLMProviderName,
  type LLMProviderPurpose,
  type LLMProviderView,
  type WellKnownLLMProviderDescriptor,
  type ModelConfiguration,
  type ReasoningEffortOverride,
} from "@/lib/languageModels/types";
import {
  ALL_REASONING_STOPS,
  maxReasoningStop,
  minReasoningStop,
} from "@/sections/model-selector/setting-controls";
import * as Yup from "yup";
import type { ModelConfigurationUpsertRequest } from "@onyx-ai/shared/api";
import type { ImageGenerationProviderModel } from "@/lib/imageGeneration/types";
import type { useTranslations } from "next-intl";
import { holdsAllModels } from "@/lib/languageModels/utils";
import { useWellKnownLLMProvider } from "@/lib/languageModels/hooks";

/** Translator for the `admin.languageModels.modals` namespace, threaded into
 *  helpers that live outside a component and so cannot call the hook. */
export type LlmModalsTranslator = ReturnType<
  typeof useTranslations<"admin.languageModels.modals">
>;

function isVoiceModel(model: ModelConfiguration): boolean {
  return model.supports_stt === true || model.supports_tts === true;
}

/** The models a form lists: one section's, or `"all"` for a type's merged
 *  provider, which holds chat, decision and voice models together. */
export type ModelSection = LLMProviderPurpose | "all";

/** The section of a form for `purpose` on a provider of `providerName`. */
export function modelSection(
  providerName: string,
  purpose: LLMProviderPurpose
): ModelSection {
  return holdsAllModels(providerName, purpose) ? "all" : purpose;
}

/**
 * The models a provider row of `section` lists: a voice row its speech models,
 * a decision row its decision models, a chat row the rest, and a merged row
 * all of them. A section row's models carry only its section's capabilities:
 * a chat row's lose the decision flag, and a decision row's serve only
 * decisions. Decision models are opt-in, so none comes selected.
 */
export function modelsForPurpose<T extends ModelConfiguration>(
  models: T[],
  purpose: ModelSection
): T[] {
  switch (purpose) {
    case "all":
      return models;
    case "voice":
      return models.filter(isVoiceModel);
    case "decision":
      return models
        .filter((model) => model.supports_decisions === true)
        .map((model) => ({
          ...model,
          is_enabled: false,
          supports_chat: false,
          supports_image_input: false,
        }));
    case "chat":
      return models
        .filter(
          (model) =>
            !isVoiceModel(model) &&
            !(
              model.supports_decisions === true && model.supports_chat === false
            )
        )
        .map((model) =>
          model.supports_decisions
            ? { ...model, supports_decisions: false }
            : model
        );
  }
}

/** Builds the merged model list from existing + well-known, deduped by name,
 *  keeping the models of the row's section. */
function buildModelConfigurations(
  purpose: ModelSection,
  existingLlmProvider?: LLMProviderView,
  wellKnownLLMProvider?: WellKnownLLMProviderDescriptor
): ModelConfiguration[] {
  const existingModels = existingLlmProvider?.model_configurations ?? [];
  const wellKnownModels = wellKnownLLMProvider?.known_models ?? [];

  const modelMap = new Map<string, ModelConfiguration>();
  wellKnownModels.forEach((m) => modelMap.set(m.name, m));
  // A decision row's saved model without the decision flag (from a shared
  // chat connection) leaves the catalog's decision model in place.
  existingModels
    .filter((m) => purpose !== "decision" || m.supports_decisions)
    .forEach((m) => modelMap.set(m.name, m));
  // A decision row's selected models are its visible ones. DECISION is a
  // capability, so a deselected model kept for its cost override still has it.
  const savedDecisionModels = new Set(
    existingModels
      .filter((m) => m.supports_decisions && m.is_enabled)
      .map((m) => m.name)
  );

  return modelsForPurpose(Array.from(modelMap.values()), purpose).map((m) =>
    clampModelSettings(
      purpose === "decision" && savedDecisionModels.has(m.name)
        ? { ...m, is_enabled: true }
        : m
    )
  );
}

/**
 * A model as a save sends it: only the fields the save request takes. The
 * form holds each model as the API returned it, and the API reads some of
 * the fields it returns as instructions when a save sends them back. A rename
 * was lost that way.
 */
export function modelConfigurationRequest(
  model: ModelConfiguration
): ModelConfigurationUpsertRequest {
  return {
    name: model.name,
    base_model: model.base_model,
    is_enabled: model.is_enabled,
    display_name: model.display_name,
    max_input_tokens: model.max_input_tokens,
    supports_chat: model.supports_chat,
    supports_decisions: model.supports_decisions,
    supports_stt: model.supports_stt,
    supports_tts: model.supports_tts,
    supports_image_input: model.supports_image_input,
    supports_reasoning: model.supports_reasoning,
    is_router: model.is_router ?? false,
    reasoning_effort_max: model.reasoning_effort_max,
    reasoning_effort_default: model.reasoning_effort_default,
    temperature_default: model.temperature_default,
  };
}

/** Shared initial values for all LLM provider forms (both onboarding and
 *  admin). `purpose` picks the section whose models the form lists. */
export function useInitialValues(
  providerName: LLMProviderName,
  existingLlmProvider?: LLMProviderView,
  purpose: LLMProviderPurpose = "chat"
) {
  const { wellKnownLLMProvider } = useWellKnownLLMProvider(providerName);

  const modelConfigurations = buildModelConfigurations(
    modelSection(providerName, purpose),
    existingLlmProvider,
    wellKnownLLMProvider ?? undefined
  );

  const testModelName =
    modelConfigurations.find((m) => m.is_enabled)?.name ??
    wellKnownLLMProvider?.recommended_default_model?.name;
  return {
    id: existingLlmProvider?.id,
    provider: existingLlmProvider?.provider ?? providerName,
    name: existingLlmProvider?.name ?? undefined,
    api_key: existingLlmProvider?.api_key ?? undefined,
    api_base: existingLlmProvider?.api_base ?? undefined,
    is_public: existingLlmProvider?.is_public ?? true,
    is_auto_mode: existingLlmProvider?.is_auto_mode ?? true,
    groups: existingLlmProvider?.groups ?? [],
    personas: existingLlmProvider?.personas ?? [],
    model_configurations: modelConfigurations,
    test_model_name: testModelName,
  };
}

interface ValidationSchemaOptions {
  apiKey?: boolean;
  apiBase?: boolean;
  extra?: Yup.ObjectShape;
}

/**
 * Builds the validation schema for a modal.
 *
 * @param t — translator for the modal namespace.
 * @param isOnboarding — controls the base schema:
 *   - `true`:  minimal (only `test_model_name`).
 *   - `false`: full admin schema (display name, access, models, etc.).
 * @param options.apiKey — require `api_key`.
 * @param options.apiBase — require `api_base`.
 * @param options.extra — arbitrary Yup fields for provider-specific validation.
 */
export function buildValidationSchema(
  t: LlmModalsTranslator,
  isOnboarding: boolean,
  { apiKey, apiBase, extra }: ValidationSchemaOptions = {}
) {
  const providerFields: Yup.ObjectShape = {
    ...(apiKey && {
      api_key: Yup.string().required(t("validation.apiKeyRequired")),
    }),
    ...(apiBase && {
      api_base: Yup.string().required(t("validation.apiBaseRequired")),
    }),
    ...extra,
  };

  if (isOnboarding) {
    return Yup.object().shape({
      test_model_name: Yup.string().required(t("validation.modelNameRequired")),
      ...providerFields,
    });
  }

  return Yup.object({
    name: Yup.string().optional(),
    is_public: Yup.boolean().required(),
    is_auto_mode: Yup.boolean().required(),
    groups: Yup.array().of(Yup.number()),
    personas: Yup.array().of(Yup.number()),
    // A provider kept only for image models has no chat model to test with.
    test_model_name: Yup.string().when("model_configurations", {
      is: (models: ModelConfiguration[] | undefined) =>
        (models ?? []).some((m) => m.is_enabled),
      then: (schema) => schema.required(t("validation.modelNameRequired")),
    }),
    ...providerFields,
  });
}

/** Base form values that all provider forms share. */
export interface BaseLLMFormValues {
  id?: number;
  name?: string;
  api_key?: string;
  /** Zoom's second credential; the stored one shows as a placeholder. */
  api_secret?: string;
  api_base?: string;
  /** Model name used for the test request — automatically derived. */
  test_model_name?: string;
  is_public: boolean;
  is_auto_mode: boolean;
  groups: number[];
  personas: number[];
  /** The full model list with is_enabled set directly by user interaction. */
  model_configurations: ModelConfiguration[];
  custom_config?: Record<string, string>;
  /**
   * Image models checked or cleared since the modal opened, by model name.
   * Absent while nothing changed, so the form stays pristine. Sent with the
   * provider as `image_models`, in the same save.
   */
  image_model_changes?: Record<string, ImageModelChange>;
  /**
   * Image generation models a model fetch found (Azure image deployments),
   * listed as opt-in image rows. Form state; a connected one sends its
   * base_model with `image_models`.
   */
  image_model_candidates?: ImageModelCandidate[];
  /**
   * Defaults this save moves or clears, by the backend's role name, set by
   * the confirmation that a save unchecking a default's model asks for.
   * Sent with the provider.
   */
  default_changes?: Record<string, DefaultModelRequest | null>;
}

/** A role's new model in a provider save. With no `provider_id`, the model is
 *  on the provider being saved. */
export interface DefaultModelRequest {
  provider_id?: number;
  model_name: string;
}

/** An image model a fetch found, with the model behind the deployment. */
export interface ImageModelCandidate {
  name: string;
  base_model: string | null;
  /** The saved image row's selection, when the provider has one. A save
   *  sends every candidate with a saved row, so the row stores this
   *  `base_model`, as a fetched chat row does. */
  is_enabled?: boolean;
}

/** A staged change to one image model of the provider. */
export interface ImageModelChange {
  /** Whether the model is selected, as `is_enabled` is for every model. */
  isEnabled: boolean;
  /** A new name: a string, null to show the model's own name, or undefined
   *  when unchanged. A model with no saved row saves it only if selected. */
  displayName?: string | null;
}

/** Bound stored policy by current capability, which can shrink after a save. */
export function clampModelSettings<
  T extends Pick<
    ModelConfiguration,
    | "supported_reasoning_efforts"
    | "reasoning_effort_max"
    | "reasoning_effort_default"
  >,
>(model: T): T {
  const highestIndex = maxReasoningStop(model.supported_reasoning_efforts);
  if (highestIndex < 0) return model;
  const lowestIndex = minReasoningStop(model.supported_reasoning_efforts);
  const bound = (effort: ReasoningEffortOverride | null | undefined) => {
    if (!effort) return effort;
    const index = ALL_REASONING_STOPS.indexOf(effort);
    if (index > highestIndex) return ALL_REASONING_STOPS[highestIndex];
    return index < lowestIndex ? ALL_REASONING_STOPS[lowestIndex] : effort;
  };
  return {
    ...model,
    reasoning_effort_max: bound(model.reasoning_effort_max),
    reasoning_effort_default: bound(model.reasoning_effort_default),
  };
}

/**
 * Merges a freshly-fetched model list with the current form state so that
 * refreshing the model list does not clobber the user's selections. Call it
 * from a functional `setValues` so a fetch that lands late cannot revert edits
 * made while it was in flight.
 *
 * - Models of other sections are dropped (`modelsForPurpose`).
 * - If the form has no models yet (first fetch / onboarding), the fetched
 *   list is used with only settings clamped, so each provider's own default
 *   `is_enabled` applies, except that decision-only models start unselected.
 * - Otherwise, models that already exist in the form keep their prior unsaved
 *   edits (visibility, rename, admin settings), and newly-discovered models are
 *   added unselected so the user can opt-in explicitly.
 */
export function mergeFetchedModelConfigurations(
  fetched: ModelConfiguration[],
  existing: ModelConfiguration[],
  purpose: ModelSection = "chat"
): ModelConfiguration[] {
  // Discovery lists the models of every section; a form keeps its own.
  const sectionModels = modelsForPurpose(fetched, purpose);
  if (existing.length === 0)
    return sectionModels.map((model) =>
      clampModelSettings(
        model.supports_decisions === true && model.supports_chat === false
          ? { ...model, is_enabled: false }
          : model
      )
    );
  const priorByName = new Map(existing.map((m) => [m.name, m]));
  return sectionModels.map((model) => {
    const prior = priorByName.get(model.name);
    if (!prior) return clampModelSettings({ ...model, is_enabled: false });
    // Unsaved edits live only in form state, so a refetch has to carry them.
    return clampModelSettings({
      ...model,
      // A listing without a context window keeps the prior one, unless the
      // model behind the name changed and the prior one was for another model.
      // A null base_model means the name is the model.
      max_input_tokens:
        model.max_input_tokens ??
        ((model.base_model ?? model.name) === (prior.base_model ?? prior.name)
          ? prior.max_input_tokens
          : null),
      is_enabled: prior.is_enabled,
      display_name: prior.display_name,
      reasoning_effort_max: prior.reasoning_effort_max,
      reasoning_effort_default: prior.reasoning_effort_default,
      temperature_default: prior.temperature_default,
    });
  });
}

/**
 * Functional `setValues` updater that appends the models of `models` the form
 * does not list yet. Listed models keep the admin's edits; added ones keep
 * the selection `useInitialValues` gave them.
 */
export function withMissingModels<
  T extends { model_configurations: ModelConfiguration[] },
>(models: ModelConfiguration[]) {
  return (prev: T): T => {
    const listed = new Set(prev.model_configurations.map((m) => m.name));
    const missing = models.filter((m) => !listed.has(m.name));
    return missing.length === 0
      ? prev
      : {
          ...prev,
          model_configurations: [...prev.model_configurations, ...missing],
        };
  };
}

/** Functional `setValues` updater applying {@link mergeFetchedModelConfigurations}.
 *  Fetched image generation models replace the form's image candidates;
 *  `savedImageModels` gives each one with a saved image row its selection. */
export function withFetchedModels<
  T extends {
    model_configurations: ModelConfiguration[];
    image_model_candidates?: ImageModelCandidate[];
    image_model_changes?: Record<string, ImageModelChange>;
  },
>(
  fetched: ModelConfiguration[],
  purpose: ModelSection = "chat",
  savedImageModels: ImageGenerationProviderModel[] = []
) {
  const imageModels = fetched.filter((m) => m.supports_image_generation);
  const savedSelection = new Map(
    savedImageModels
      .filter(
        (m) => m.model_configuration_id !== null && m.supports_image_generation
      )
      .map((m) => [m.name, m.is_enabled])
  );
  const fetchedImageNames = new Set(imageModels.map((m) => m.name));
  return (prev: T): T => {
    // A change staged for a candidate the fetch no longer lists would save
    // that deployment without the model behind it.
    const dropped = new Set(
      (prev.image_model_candidates ?? [])
        .map((candidate) => candidate.name)
        .filter((name) => !fetchedImageNames.has(name))
    );
    return {
      ...prev,
      model_configurations: mergeFetchedModelConfigurations(
        fetched.filter((m) => !m.supports_image_generation),
        prev.model_configurations,
        purpose
      ),
      image_model_candidates: imageModels.map((m) => ({
        name: m.name,
        base_model: m.base_model ?? null,
        ...(savedSelection.has(m.name) && {
          is_enabled: savedSelection.get(m.name),
        }),
      })),
      ...(prev.image_model_changes && {
        image_model_changes: Object.fromEntries(
          Object.entries(prev.image_model_changes).filter(
            ([name]) => !dropped.has(name)
          )
        ),
      }),
    };
  };
}

export type TestApiKeyResult =
  | { ok: true }
  | { ok: false; errorMessage: string };
