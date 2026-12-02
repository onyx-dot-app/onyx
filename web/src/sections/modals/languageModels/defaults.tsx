"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { InputHorizontal, Section } from "@opal/layouts";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import type { ModelRoleName } from "@/lib/badges/components";
import {
  useAdminLanguageModels,
  useAdminLanguageModelsWithImageModels,
  useDecisionModel,
} from "@/lib/languageModels/hooks";
import type {
  DefaultModel,
  LLMProviderView,
  ModelCapability,
  ModelConfiguration,
} from "@/lib/languageModels/types";
import { useSettings } from "@/lib/settings/hooks";
import { useImageGenerationConfigs } from "@/lib/imageGeneration/hooks";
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
 *  stand-in for a model the save connects), or null for the role's "no
 *  model" choice (Chat Default). */
export interface DefaultChoice {
  id: number | null;
  /** Search Decision only: picked from the decision-models section. */
  fromDecision: boolean;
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
  "decision",
  "craft",
];

/** Every default the deployment holds, chat first. */
export function useCurrentDefaults(): CurrentDefault[] {
  const {
    defaultText,
    defaultVision,
    defaultChatNaming,
    defaultSearchSelection,
    defaultCraft,
  } = useAdminLanguageModels();
  const { model: decision } = useDecisionModel();
  const { defaultConfig: imageDefault } = useImageGenerationConfigs();

  return useMemo(() => {
    const byRole: Partial<Record<DefaultRole, DefaultModel | null>> = {
      chat: defaultText,
      image_processing: defaultVision,
      chat_naming: defaultChatNaming,
      search_selection: defaultSearchSelection,
      decision,
      craft: defaultCraft,
    };
    const defaults: CurrentDefault[] = [];
    for (const role of ROLE_ORDER) {
      if (role === "image_generation") {
        if (imageDefault) {
          defaults.push({
            role,
            providerId: imageDefault.llm_provider_id,
            modelName: imageDefault.model_name,
          });
        }
        continue;
      }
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
    defaultCraft,
    decision,
    imageDefault,
  ]);
}

/** Whether a model can hold `role`'s default. */
function canHold(role: DefaultRole, model: ModelConfiguration): boolean {
  if (role === "image_generation")
    return model.supports_image_generation === true;
  if (!model.is_visible || model.id == null) return false;
  if (role === "decision") return model.supports_decisions === true;
  if (model.supports_chat === false) return false;
  return role !== "image_processing" || model.supports_image_input;
}

/** The candidates for each affected default, and whether they are known. */
export interface DefaultCandidates {
  candidates: (role: DefaultRole) => LLMProviderView[];
  /** Both candidate lists loaded. Until then, a default must not be moved or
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
  disconnecting,
  connecting,
}: {
  exclude?: number;
  override?: LLMProviderView;
  /** Image models of `override` that the save disconnects. */
  disconnecting?: ReadonlySet<string>;
  /** Image models of `override` that the save connects. They have no id
   *  yet, so each gets a negative stand-in. */
  connecting?: readonly ImageGenerationProviderModel[];
}): DefaultCandidates {
  const { llmProviders, error: llmProvidersError } =
    useAdminLanguageModelsWithImageModels();
  const { providers: decisionProviders, error: decisionProvidersError } =
    useDecisionModel();

  const candidates = (role: DefaultRole) => {
    const source =
      role === "decision" ? (decisionProviders ?? []) : (llmProviders ?? []);
    return source
      .filter((provider) => provider.id !== exclude)
      .map((provider) =>
        override && provider.id === override.id
          ? {
              ...override,
              // The form leaves image models out; keep the connected ones.
              model_configurations: [
                ...override.model_configurations,
                ...provider.model_configurations.filter(
                  (m) =>
                    m.supports_image_generation === true &&
                    !disconnecting?.has(m.name)
                ),
                ...(connecting ?? []).map(stagedImageModel),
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
    ready:
      llmProviders !== undefined &&
      decisionProviders !== undefined &&
      !llmProvidersError &&
      !decisionProvidersError,
  };
}

/** An image model the save connects, as a candidate. Its id is a negative
 *  stand-in: the model has no row yet, and the backend takes it by name. */
function stagedImageModel(
  model: ImageGenerationProviderModel,
  index: number
): ModelConfiguration {
  return {
    id: -(index + 1),
    name: model.name,
    display_name: model.display_name ?? undefined,
    effectiveDisplayName: model.display_name || model.name,
    is_visible: false,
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
  if (OPTIONAL_ROLES.has(role)) return null;
  return models.length === 1 ? (models[0]?.id ?? null) : null;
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
    const choice = choices[current.role];
    // A decision model picked for Search Decision holds the decision role,
    // as the Search Decision setting saves it.
    if (current.role === "search_selection" && choice?.fromDecision) {
      defaultChanges.decision =
        choice.id === null
          ? null
          : choiceToDefault(candidates("decision"), choice.id);
      defaultChanges.search_selection = null;
      continue;
    }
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
  const decisionModels = useTranslations("admin.decisionModels");
  const indexSettings = useTranslations("admin.indexSettings");
  const craftPreferences = useTranslations("admin.craftPreferences");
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
    decision: {
      title: decisionModels("decisionModel.title"),
      description: decisionModels("decisionModel.description"),
      lost: t("flows.decision.lost"),
    },
    craft: {
      title: craftPreferences("defaultModel.label"),
      lost: t("cleared"),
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
]);

const CHAT: readonly ModelCapability[] = ["chat"];
const VISION: readonly ModelCapability[] = ["vision"];
const DECISION: readonly ModelCapability[] = ["decision"];
const IMAGE: readonly ModelCapability[] = ["image"];

interface RoleSelectProps {
  role: DefaultRole;
  providers: LLMProviderView[];
  /** Shows the only candidate, already chosen. */
  disabled?: boolean;
  /** Decision models, for Search Decision's decision section. */
  decisionProviders: LLMProviderView[];
  choice: DefaultChoice | undefined;
  onChange: (choice: DefaultChoice) => void;
}

/** A role's select, with the same props as the setting that picks it. */
function RoleSelect({
  role,
  providers,
  disabled,
  decisionProviders,
  choice,
  onChange,
}: RoleSelectProps) {
  const chatPreferences = useTranslations("admin.chatPreferences");
  const settings = useSettings();
  const grouped = !settings.hide_provider_grouping;
  const value = choice?.id ?? null;
  const pick = (id: number | null) => onChange({ id, fromDecision: false });

  switch (role) {
    case "chat_naming":
    case "search_selection":
      return (
        <SimpleModelSelector
          nullable
          capabilities={CHAT}
          // Unset, a task runs on the chat's own model.
          globalDefault={{
            label: chatPreferences("taskModels.chatDefault.label"),
          }}
          decisionSection={
            role === "search_selection"
              ? {
                  title: chatPreferences("searchDecisionModel.decisionSection"),
                  providers: decisionProviders,
                  selected: choice?.fromDecision ?? false,
                  onChange: (id) => onChange({ id, fromDecision: true }),
                }
              : undefined
          }
          providers={providers}
          value={value}
          grouped={grouped}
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
    case "decision":
      return (
        <SimpleModelSelector
          capabilities={DECISION}
          providers={providers}
          value={value}
          grouped={grouped}
          disabled={disabled}
          onChange={pick}
        />
      );
    case "chat":
    case "craft":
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
            {/* A role that works unset always has a select. */}
            {optional || count > 0 ? (
              <RoleSelect
                role={current.role}
                providers={options}
                disabled={!optional && count === 1}
                decisionProviders={candidates("decision")}
                choice={
                  optional
                    ? choices[current.role]
                    : {
                        id: effectiveChoice(current.role, candidates, choices),
                        fromDecision: false,
                      }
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
