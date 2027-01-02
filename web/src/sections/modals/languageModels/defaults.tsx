"use client";

import type { DefaultModel } from "@onyx-ai/shared/api";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { SvgSlash } from "@opal/icons";
import { InputHorizontal, Section } from "@opal/layouts";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import type { ModelRoleName } from "@/lib/badges/components";
import {
  useAdminLanguageModels,
  useAdminLanguageModelsWithImageModels,
} from "@/lib/languageModels/hooks";
import type {
  LLMProviderView,
  ModelConfiguration,
} from "@/lib/languageModels/types";
import type { ModelCapability } from "@/lib/languageModels/capabilities";
import { useSettings } from "@/lib/settings/hooks";
import type { ImageGenerationProviderModel } from "@/lib/imageGeneration/types";

/** A deployment default: the backend's `ModelRole`. */
export type DefaultRole = ModelRoleName;

/** A default the deployment holds now. */
export interface CurrentDefault {
  role: DefaultRole;
  providerId: number;
  modelName: string;
}

/** A replacement picked in a role's select: a model configuration id (or a
 *  stand-in for a model the save selects), or null for the role's "no
 *  model" choice (Chat Default). */
export interface DefaultChoice {
  id: number | null;
}

/** The chosen replacement per affected default. A role with a "no model"
 *  choice that is not picked keeps that choice. */
export type DefaultChoices = Partial<Record<DefaultRole, DefaultChoice>>;

const ROLE_ORDER: DefaultRole[] = [
  "chat",
  "image_generation",
  "image_processing",
  "chat_naming",
  "search_selection",
  "memory_dreaming",
  "auto_approval",
  "stt",
  "tts",
];

/** Every default the deployment holds, chat first. */
export function useCurrentDefaults(): CurrentDefault[] {
  const {
    defaultText,
    defaultVision,
    defaultChatNaming,
    defaultSearchSelection,
    defaultMemoryDreaming,
    defaultAutoApproval,
    defaultStt,
    defaultTts,
  } = useAdminLanguageModels();
  const { defaultImageGeneration } = useAdminLanguageModelsWithImageModels();

  return useMemo(() => {
    const byRole: Partial<Record<DefaultRole, DefaultModel | null>> = {
      chat: defaultText,
      image_processing: defaultVision,
      chat_naming: defaultChatNaming,
      search_selection: defaultSearchSelection,
      memory_dreaming: defaultMemoryDreaming,
      auto_approval: defaultAutoApproval,
      stt: defaultStt,
      tts: defaultTts,
      image_generation: defaultImageGeneration,
    };
    const defaults: CurrentDefault[] = [];
    for (const role of ROLE_ORDER) {
      const model = byRole[role];
      if (model) {
        defaults.push({
          role,
          providerId: model.provider_id,
          modelName: model.model_name,
        });
      }
    }
    return defaults;
  }, [
    defaultText,
    defaultVision,
    defaultChatNaming,
    defaultSearchSelection,
    defaultMemoryDreaming,
    defaultAutoApproval,
    defaultStt,
    defaultTts,
    defaultImageGeneration,
  ]);
}

// Unset, each of these runs on the chat default ("Chat Default" in its select).
const CHAT_DEFAULT_FOLLOWERS: DefaultRole[] = [
  "chat_naming",
  "search_selection",
  "memory_dreaming",
];

/**
 * The roles a provider serves, for its "Default X" tags: the defaults it
 * holds, and on the chat default's provider also each role that is left on
 * Chat Default.
 */
export function useProviderDefaultRoles(providerId: number): DefaultRole[] {
  const currentDefaults = useCurrentDefaults();
  return useMemo(() => {
    const holdsChat = currentDefaults.some(
      (current) => current.role === "chat" && current.providerId === providerId
    );
    return ROLE_ORDER.filter((role) => {
      const current = currentDefaults.find((held) => held.role === role);
      if (current) return current.providerId === providerId;
      return holdsChat && CHAT_DEFAULT_FOLLOWERS.includes(role);
    });
  }, [currentDefaults, providerId]);
}

/** Whether a model can hold `role`'s default. */
function canHold(role: DefaultRole, model: ModelConfiguration): boolean {
  if (!model.is_enabled || model.id == null) return false;
  if (role === "image_generation")
    return model.supports_image_generation === true;
  if (role === "stt") return model.supports_stt === true;
  if (role === "tts") return model.supports_tts === true;
  // Search Decision takes a chat or a decision model; Auto Approval only a
  // decision model.
  if (role === "auto_approval") return model.supports_decisions === true;
  if (role === "search_selection" && model.supports_decisions === true)
    return true;
  if (model.supports_chat === false) return false;
  return role !== "image_processing" || model.supports_image_input;
}

/** The candidates for each affected default, and whether they are known. */
export interface DefaultCandidates {
  candidates: (role: DefaultRole) => LLMProviderView[];
  /** The candidate list loaded. Until then, a default must not be moved or
   *  cleared: an empty list would read as "no other model". */
  ready: boolean;
}

/**
 * The providers whose models can take over each affected default.
 * `exclude` drops a provider being deleted; `override` replaces a provider
 * with its form state, for a save that changes its models.
 */
export function useDefaultCandidates({
  exclude,
  override,
  deselecting,
  selecting,
}: {
  exclude?: number;
  override?: LLMProviderView;
  /** Image models of `override` that the save deselects. */
  deselecting?: ReadonlySet<string>;
  /** Image models of `override` that the save selects. Each gets a
   *  negative stand-in id: the backend takes it by name. */
  selecting?: readonly ImageGenerationProviderModel[];
}): DefaultCandidates {
  const { llmProviders, error: llmProvidersError } =
    useAdminLanguageModelsWithImageModels();

  const candidates = (role: DefaultRole) => {
    return (llmProviders ?? [])
      .filter((provider) => provider.id !== exclude)
      .map((provider) =>
        override && provider.id === override.id
          ? {
              ...override,
              // The form leaves image models out; keep the selected ones.
              model_configurations: [
                ...override.model_configurations,
                ...provider.model_configurations.filter(
                  (m) =>
                    m.supports_image_generation === true &&
                    !deselecting?.has(m.name)
                ),
                ...(selecting ?? []).map(stagedImageModel),
              ],
            }
          : provider
      )
      .map((provider) => ({
        ...provider,
        model_configurations: provider.model_configurations.filter((model) =>
          canHold(role, model)
        ),
      }))
      .filter((provider) => provider.model_configurations.length > 0);
  };

  return {
    candidates,
    ready: llmProviders !== undefined && !llmProvidersError,
  };
}

/** An image model the save selects, as a candidate. Its id is a negative
 *  stand-in: the model may have no row yet, and the backend takes it by
 *  name. */
function stagedImageModel(
  model: ImageGenerationProviderModel,
  index: number
): ModelConfiguration {
  return {
    id: -(index + 1),
    name: model.name,
    display_name: model.display_name ?? null,
    starter_display_name: model.starter_display_name ?? null,
    is_enabled: true,
    max_input_tokens: null,
    supports_image_input: false,
    supports_reasoning: false,
    supports_chat: false,
    supports_image_generation: true,
  };
}

/** The model a choice names, as the backend's default. */
export function choiceToDefault(
  candidates: LLMProviderView[],
  modelConfigurationId: number
): DefaultModel | null {
  for (const provider of candidates) {
    const model = provider.model_configurations.find(
      (m) => m.id === modelConfigurationId
    );
    if (model) return { provider_id: provider.id, model_name: model.name };
  }
  return null;
}

/** Every model that can take over `role`. */
function candidateModels(
  candidates: (role: DefaultRole) => LLMProviderView[],
  role: DefaultRole
): ModelConfiguration[] {
  return candidates(role).flatMap((provider) => provider.model_configurations);
}

/**
 * The model that takes over `role`: the admin's pick while it is still a
 * candidate, or the only candidate. With more candidates and no pick, there
 * is none yet; with no candidates, the role is cleared.
 */
function effectiveChoice(
  role: DefaultRole,
  candidates: (role: DefaultRole) => LLMProviderView[],
  choices: DefaultChoices
): number | null {
  const models = candidateModels(candidates, role);
  const picked = choices[role]?.id;
  if (picked != null && models.some((m) => m.id === picked)) return picked;
  if (OPTIONAL_ROLES.has(role) || disabledByChoice(role, choices)) return null;
  return models.length === 1 ? (models[0]?.id ?? null) : null;
}

/** The admin picked the Disable row of a role that a model can be turned
 *  off for. */
function disabledByChoice(role: DefaultRole, choices: DefaultChoices): boolean {
  return DISABLEABLE_ROLES.has(role) && choices[role]?.id === null;
}

/** The backend's role changes for the chosen replacements: a model, or null
 *  to clear the role. */
export function buildDefaultChanges(
  affected: CurrentDefault[],
  candidates: (role: DefaultRole) => LLMProviderView[],
  choices: DefaultChoices
): Record<string, DefaultModel | null> {
  const defaultChanges: Record<string, DefaultModel | null> = {};
  for (const current of affected) {
    const id = effectiveChoice(current.role, candidates, choices);
    defaultChanges[current.role] =
      id === null ? null : choiceToDefault(candidates(current.role), id);
  }
  return defaultChanges;
}

/** Whether every affected default that has a choice to make has made it:
 *  a role with two or more candidates needs the admin's pick. */
export function choicesComplete(
  affected: CurrentDefault[],
  candidates: (role: DefaultRole) => LLMProviderView[],
  choices: DefaultChoices
): boolean {
  return affected.every(
    (d) =>
      OPTIONAL_ROLES.has(d.role) ||
      disabledByChoice(d.role, choices) ||
      candidateModels(candidates, d.role).length < 2 ||
      effectiveChoice(d.role, candidates, choices) !== null
  );
}

/**
 * A role's row copy: the exact title and description of the setting that
 * picks its model, and what happens when no model can take it over.
 */
function useRoleCopy(): Record<
  DefaultRole,
  { title: string; description?: string; lost?: string }
> {
  const t = useTranslations("admin.languageModels.defaultChanges");
  const languageModels = useTranslations("admin.languageModels");
  const chatPreferences = useTranslations("admin.chatPreferences");
  const indexSettings = useTranslations("admin.indexSettings");
  const voice = useTranslations("admin.voice.defaultModels");
  return {
    chat: {
      title: languageModels("defaultModel.title"),
      description: languageModels("defaultModel.description"),
      lost: t("flows.chat.lost"),
    },
    image_generation: {
      title: languageModels("imageGeneration.defaultModel.title"),
      description: languageModels("imageGeneration.defaultModel.description"),
      lost: t("flows.imageGeneration.lost"),
    },
    image_processing: {
      title: indexSettings("captioningModel.title"),
      description: indexSettings("captioningModel.description"),
      lost: t("flows.imageProcessing.lost"),
    },
    chat_naming: {
      title: chatPreferences("chatNaming.title"),
      description: chatPreferences("chatNaming.description"),
    },
    search_selection: {
      title: chatPreferences("searchDecisionModel.title"),
      description: chatPreferences("searchDecisionModel.description"),
    },
    memory_dreaming: {
      title: chatPreferences("memoryDreamingModel.title"),
      description: chatPreferences("memoryDreamingModel.description"),
    },
    auto_approval: {
      title: chatPreferences("autoApprovalModel.title"),
      description: chatPreferences("autoApprovalModel.description"),
      lost: t("flows.autoApproval.lost"),
    },
    stt: {
      title: voice("stt.title"),
      description: voice("stt.description"),
      lost: t("flows.stt.lost"),
    },
    tts: {
      title: voice("tts.title"),
      description: voice("tts.description"),
      lost: t("flows.tts.lost"),
    },
  };
}

/** Roles that work with no model of their own: unset, a task runs on the
 *  chat model (Chat Default). Every other role's feature needs a model, so
 *  its replacement is the only candidate, the admin's pick among several,
 *  or nothing, which turns the feature off. */
const OPTIONAL_ROLES: ReadonlySet<DefaultRole> = new Set([
  "chat_naming",
  "search_selection",
  "memory_dreaming",
]);

/** Roles whose feature an admin can turn off here (a Disable row); unset,
 *  the feature is off rather than on the chat model. */
const DISABLEABLE_ROLES: ReadonlySet<DefaultRole> = new Set(["auto_approval"]);

const CHAT: readonly ModelCapability[] = ["chat"];
const CHAT_OR_DECISION: readonly ModelCapability[] = ["chat", "decision"];
const DECISION: readonly ModelCapability[] = ["decision"];
const VISION: readonly ModelCapability[] = ["vision"];
const IMAGE: readonly ModelCapability[] = ["image"];
const STT: readonly ModelCapability[] = ["stt"];
const TTS: readonly ModelCapability[] = ["tts"];

interface RoleSelectProps {
  role: DefaultRole;
  providers: LLMProviderView[];
  /** Shows the only candidate, already chosen. */
  disabled?: boolean;
  choice: DefaultChoice | undefined;
  onChange: (choice: DefaultChoice) => void;
}

/** A role's select, with the same props as the setting that picks it. */
function RoleSelect({
  role,
  providers,
  disabled,
  choice,
  onChange,
}: RoleSelectProps) {
  const chatPreferences = useTranslations("admin.chatPreferences");
  const settings = useSettings();
  const grouped = !settings.hide_provider_grouping;
  const value = choice?.id ?? null;
  const pick = (id: number | null) => onChange({ id });

  switch (role) {
    case "chat_naming":
    case "search_selection":
    case "memory_dreaming":
      return (
        <SimpleModelSelector
          nullable
          capabilities={role === "search_selection" ? CHAT_OR_DECISION : CHAT}
          globalDefault={{
            label: chatPreferences("taskModels.chatDefault.label"),
          }}
          providers={providers}
          value={value}
          grouped={grouped}
          onChange={pick}
        />
      );
    case "stt":
    case "tts":
      return (
        <SimpleModelSelector
          capabilities={role === "stt" ? STT : TTS}
          providers={providers}
          value={value}
          grouped={grouped}
          disabled={disabled}
          onChange={pick}
        />
      );
    case "image_generation":
      return (
        <SimpleModelSelector
          capabilities={IMAGE}
          providers={providers}
          value={value}
          disabled={disabled}
          onChange={pick}
        />
      );
    case "auto_approval":
      return (
        <SimpleModelSelector
          nullable
          capabilities={DECISION}
          globalDefault={{
            icon: SvgSlash,
            label: chatPreferences("taskModels.disableAutoApproval.label"),
          }}
          // Picking Disable must record a choice even while none is made.
          emitNullWhenEmpty={choice === undefined}
          providers={providers}
          value={value}
          grouped={grouped}
          disabled={disabled}
          onChange={pick}
        />
      );
    case "image_processing":
      return (
        <SimpleModelSelector
          capabilities={VISION}
          providers={providers}
          value={value}
          grouped={grouped}
          disabled={disabled}
          onChange={pick}
        />
      );
    case "chat":
      return (
        <SimpleModelSelector
          capabilities={CHAT}
          providers={providers}
          value={value}
          grouped={grouped}
          disabled={disabled}
          onChange={pick}
        />
      );
  }
}

interface DefaultChoiceRowsProps {
  affected: CurrentDefault[];
  candidates: (role: DefaultRole) => LLMProviderView[];
  choices: DefaultChoices;
  onChange: (role: DefaultRole, choice: DefaultChoice) => void;
}

/**
 * One row per affected default: the only model that can take it over, a
 * picker when there are several, or, when there is none, what turns off.
 */
export function DefaultChoiceRows({
  affected,
  candidates,
  choices,
  onChange,
}: DefaultChoiceRowsProps) {
  const copy = useRoleCopy();
  return (
    <Section alignItems="stretch" gap={4} height="fit">
      {affected.map((current) => {
        const options = candidates(current.role);
        const count = candidateModels(candidates, current.role).length;
        const optional = OPTIONAL_ROLES.has(current.role);
        return (
          <InputHorizontal
            key={current.role}
            title={copy[current.role].title}
            description={copy[current.role].description}
            center
            withLabel
            fillInput
          >
            {optional || count > 0 ? (
              <RoleSelect
                role={current.role}
                providers={options}
                disabled={!optional && count === 1}
                choice={
                  optional
                    ? choices[current.role]
                    : { id: effectiveChoice(current.role, candidates, choices) }
                }
                onChange={(choice) => onChange(current.role, choice)}
              />
            ) : (
              <Text as="p" font="secondary-body" color="status-warning-05">
                {copy[current.role].lost}
              </Text>
            )}
          </InputHorizontal>
        );
      })}
    </Section>
  );
}
